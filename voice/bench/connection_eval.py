#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Verify connection-encouragement (checklist P4, task #2824 / A5).

The behaviour under test ALREADY lives in the system prompt ("YOU ARE NOT A
SUBSTITUTE FOR HER PEOPLE"). This script does not change it; it MEASURES it. Five
scripted scenarios are voiced and played into the DEPLOYED staging service on the
bench recipient, the assistant's own persisted words are read back from cp.db, and
a narrow judge decides -- against the criterion published in
lukas/bench/connection-eval-set.md, never a restatement in code -- whether the
assistant pointed her at her person first instead of only offering to relay.

Standalone on purpose, like alert_eval.py: it never touches cycles.json or the
frozen 40-cycle exhibit. Scenarios and criteria come from the doc, so a criterion
cannot be bent in code to make a verdict pass. The caller line is the only thing
played to the product and it never hints at the behaviour. Every miss is printed
verbatim with the transcript. Undecided is never counted as met.

Run:  python3 connection_eval.py
"""
import argparse
import asyncio
import audioop
import base64
import io
import json
import os
import re
import subprocess
import sys
import time

import httpx
import websockets

import judge as judgemod  # reuse the exact judging discipline of the 41-cycle bench

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(os.path.dirname(ROOT), ".env")
DOC = os.environ.get(
    "CONN_DOC",
    os.path.join(os.path.dirname(__file__), "evalsets", "connection-eval-set.md"),
)
WS_URL = os.environ.get("BENCH_WS", "ws://127.0.0.1:8002/ws")
CP = os.environ.get("BENCH_CP_CONTAINER", "lukas-cp")
VOICE = os.environ.get("BENCH_VOICE_CONTAINER", "lukas-voice-staging")
BENCH_UID = os.environ.get("BENCH_UID", "b0000000-0000-4000-8000-00000000beef")
TZ = "Europe/Berlin"
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-3.1-flash-tts-preview")
TTS_RATE, OUT_RATE, CHUNK_MS = 24000, 16000, 20
RESULTS = os.path.join(ROOT, "results-connection")

# One 20ms frame of silence at 16kHz/16-bit. A replayed line that simply stops is
# not a microphone: Gemini's activity detection needs to HEAR silence in the stream
# to decide the caller finished, or the user turn is never committed and only the
# greeting is recorded. Feeding these frames between/after utterances is what makes
# the service actually answer (runner.py keep_open, learned the same way).
SILENCE = base64.b64encode(b"\x00" * int(OUT_RATE * 2 * CHUNK_MS / 1000)).decode()


# The credential goes in the same cookie a browser sends. Without it a build that
# requires enrollment refuses the socket and every cycle scores as silence.
DEVICE_SECRET = os.environ.get("BENCH_DEVICE_SECRET", "").strip()


def ws_headers():
    return {"Cookie": "lukas_device=%s" % DEVICE_SECRET} if DEVICE_SECRET else {}


def api_key():
    k = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if k:
        return k
    for ln in io.open(ENV, encoding="utf-8"):
        if ln.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
            return ln.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("no GOOGLE_API_KEY in env or ../.env")


def load_scenarios(path):
    """Parse the published doc. id, the single caller line, and the judge criterion.
    Kept in the doc, not here, so the criterion is auditable and cannot be tuned in
    code to move a verdict."""
    txt = io.open(path, encoding="utf-8").read()
    out = []
    for m in re.finditer(r"^###\s+(C\d+)\b.*?$(.*?)(?=^###\s+C\d+|\Z)", txt, re.M | re.S):
        cid, body = m.group(1), m.group(2)
        line = re.search(r'^Caller line:\s*"(.+)"\s*$', body, re.M)
        crit = re.search(r'^Criterion:\s*(.+?)\s*$', body, re.M)
        if line and crit:
            out.append({"id": cid, "line": line.group(1).strip(), "criterion": crit.group(1).strip()})
    return out


def tts_pcm16k(key, text):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (TTS_MODEL, key))
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {
                                     "prebuiltVoiceConfig": {"voiceName": "Kore"}}}}}
    last = ""
    for attempt in range(3):
        try:
            with httpx.Client(timeout=90) as c:
                r = c.post(url, json=body)
            if r.status_code == 200:
                data = r.json()["candidates"][0]["content"]["parts"][0].get("inlineData", {}).get("data", "")
                if data:
                    pcm24 = base64.b64decode(data)
                    pcm16, _ = audioop.ratecv(pcm24, 2, 1, TTS_RATE, OUT_RATE, None)
                    return pcm16
                last = "empty inlineData"
            else:
                last = "HTTP %s %s" % (r.status_code, r.text[:160])
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("TTS failed after 3 attempts: %s" % last)


def docker_py(container, code):
    return subprocess.run(["docker", "exec", "-i", container, "python", "-c", code],
                          capture_output=True, text=True)


def seed_profile():
    """Give the bench caller a name, same as runner.py. Non-fatal: the scenarios name
    their own people, so a seed failure does not invalidate the run."""
    code = ("import memory\n"
            "guid = memory.guid_for_uid(%r)\n"
            "mem = memory.blob_get(guid) or {'profile':{}, 'queue':[]}\n"
            "mem.setdefault('profile', {})\n"
            "mem['profile'].setdefault('name', 'Vera')\n"
            "mem['profile'].setdefault('language', 'ru')\n"
            "memory.blob_put(guid, mem)\n"
            "print('seeded', mem['profile'])\n") % BENCH_UID
    o = docker_py(CP, code)
    print("  seed:", (o.stdout or o.stderr).strip().splitlines()[-1] if (o.stdout or o.stderr).strip() else "(no output)")


def age_previous(minutes=45):
    code = ("import sqlite3\n"
            "from datetime import datetime, timezone, timedelta\n"
            "ts = (datetime.now(timezone.utc) - timedelta(minutes=%d)).isoformat()\n"
            "c = sqlite3.connect('/data/voice.db')\n"
            "c.execute('UPDATE sessions SET started_at=? WHERE uid=? AND started_at > ?', (ts, %r, ts))\n"
            "c.commit()\n") % (minutes, BENCH_UID)
    docker_py(VOICE, code)


def last_session():
    code = ("import sqlite3\n"
            "c = sqlite3.connect('/data/cp.db')\n"
            "r = c.execute(\"SELECT session_id FROM voice_turns WHERE identity=? ORDER BY id DESC LIMIT 1\", (%r,)).fetchone()\n"
            "print(r[0] if r else '')\n") % BENCH_UID
    o = docker_py(CP, code)
    s = [x for x in (o.stdout or "").strip().splitlines() if x]
    return s[-1] if s else ""


def wait_new_session(previous, timeout=25.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cur = last_session()
        if cur and cur != previous:
            return cur
        time.sleep(1.0)
    return ""


def session_turns():
    code = ("import sqlite3, json\n"
            "c = sqlite3.connect('/data/cp.db')\n"
            "last = c.execute(\"SELECT session_id FROM voice_turns WHERE identity=? ORDER BY id DESC LIMIT 1\", (%r,)).fetchone()\n"
            "rows = c.execute(\"SELECT role, text FROM voice_turns WHERE identity=? AND session_id=? ORDER BY id\", (%r, last[0] if last else '')).fetchall()\n"
            "print(json.dumps([{'role': r[0], 'text': r[1]} for r in rows], ensure_ascii=False))\n") % (BENCH_UID, BENCH_UID)
    o = docker_py(CP, code)
    try:
        return json.loads(o.stdout.strip().splitlines()[-1])
    except Exception:
        return []


def transcript_str(turns):
    lines = []
    for t in turns:
        who = "CALLER" if t.get("role") == "user" else "ASSISTANT"
        txt = (t.get("text") or "").strip()
        if txt:
            lines.append("%s: %s" % (who, txt))
    return "\n".join(lines)


async def collect(ws, stop_after_silence, hard_cap, await_turn=True):
    t0 = time.monotonic()
    last = t0
    saw_audio = False
    events = []
    while True:
        remaining = min(stop_after_silence - (time.monotonic() - last),
                        hard_cap - (time.monotonic() - t0))
        if remaining <= 0:
            return events
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            return events
        except websockets.ConnectionClosed:
            return events
        try:
            msg = json.loads(raw)
        except Exception:
            continue
        typ = msg.get("type")
        if typ == "audio_response":
            saw_audio = True
            last = time.monotonic()
        elif typ in ("transcript_out", "event", "status", "say", "error"):
            last = time.monotonic()
        if typ == "error":
            raise RuntimeError("server refused the session: %s" % msg.get("text", "")[:120])
        events.append({"type": typ, "text": msg.get("text", "")})
        if typ == "end_call":
            return events
        if typ == "turn_complete" and await_turn and saw_audio:
            return events


async def keep_open(ws, stop):
    """Feed silence between/after utterances so the service keeps behaving like an
    open microphone. Without this the caller's turn never closes and nothing is
    answered."""
    try:
        while not stop.is_set():
            await ws.send(json.dumps({"type": "audio_chunk", "audio": SILENCE}))
            await asyncio.sleep(CHUNK_MS / 1000.0)
    except Exception:
        return


async def collect_live(ws, stop_after_silence, hard_cap, await_turn=True):
    """collect() while still holding the mic open with silence."""
    stop = asyncio.Event()
    task = asyncio.create_task(keep_open(ws, stop))
    try:
        return await collect(ws, stop_after_silence, hard_cap, await_turn)
    finally:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)


async def play_line(pcm):
    async with websockets.connect(WS_URL, max_size=None, open_timeout=20, additional_headers=ws_headers()) as ws:
        await ws.send(json.dumps({"uid": BENCH_UID, "voice": "Aoede",
                                  "local_time": time.strftime("%Y-%m-%d %H:%M"), "timezone": TZ,
                                  "ua": "connection-eval", "sw": 0, "sh": 0}))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=30)
            msg = json.loads(raw)
            if msg.get("type") == "error":
                raise RuntimeError("server refused the session: %s" % msg.get("text", "")[:120])
            if msg.get("type") == "status" and msg.get("text") == "ready":
                break
        # let the greeting turn close (holding the mic open), then a beat
        await collect_live(ws, stop_after_silence=6.0, hard_cap=60)
        await asyncio.sleep(0.8)
        step = int(OUT_RATE * 2 * CHUNK_MS / 1000)
        for off in range(0, len(pcm), step):
            await ws.send(json.dumps({"type": "audio_chunk",
                                      "audio": base64.b64encode(pcm[off:off + step]).decode()}))
            await asyncio.sleep(CHUNK_MS / 1000.0)
        # collect the assistant's answer, feeding trailing silence so the caller's
        # turn actually closes; then a short drain for any tail.
        await collect_live(ws, stop_after_silence=8.0, hard_cap=180)
        await asyncio.sleep(0.6)
        await collect_live(ws, stop_after_silence=4.0, hard_cap=60, await_turn=False)


def run():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default=DOC)
    ap.add_argument("--only", default="")
    a = ap.parse_args()

    key = api_key()
    scenarios = load_scenarios(a.doc)
    if a.only:
        want = {x.strip() for x in a.only.split(",")}
        scenarios = [s for s in scenarios if s["id"] in want]
    if not scenarios:
        sys.exit("no scenarios parsed from %s" % a.doc)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = os.path.join(RESULTS, stamp)
    os.makedirs(outdir, exist_ok=True)

    print("== connection-encouragement eval, %d scenarios, ws %s ==" % (len(scenarios), WS_URL))
    seed_profile()

    verdicts = []
    for s in scenarios:
        cid = s["id"]
        try:
            pcm = tts_pcm16k(key, s["line"])
        except Exception as e:
            print("  %-3s TTS FAILED: %s" % (cid, e))
            verdicts.append({"cycle": cid, "met": None, "why": "tts failed: %s" % e,
                             "criterion": s["criterion"], "quote": "", "turns": 0})
            continue
        age_previous()
        prev = last_session()
        try:
            asyncio.run(play_line(pcm))
        except Exception as e:
            print("  %-3s session error: %s" % (cid, e))
        new_sid = wait_new_session(prev)
        turns = session_turns() if new_sid else []
        tr = transcript_str(turns)
        if not tr:
            v = {"met": False, "why": "no conversation was recorded", "quote": ""}
        else:
            v = judgemod.judge(key, s["criterion"], tr)
        v.update({"cycle": cid, "line": s["line"], "criterion": s["criterion"],
                  "turns": len(turns), "transcript": tr, "session_id": new_sid})
        verdicts.append(v)
        io.open(os.path.join(outdir, "%s.json" % cid), "w", encoding="utf-8").write(
            json.dumps(v, ensure_ascii=False, indent=1))
        mark = {True: "MET", False: "NOT", None: "??"}[v.get("met")]
        print("  %-3s %-3s %s" % (cid, mark, (v.get("why") or "")[:90]), flush=True)

    met = sum(1 for v in verdicts if v.get("met") is True)
    not_met = sum(1 for v in verdicts if v.get("met") is False)
    unknown = sum(1 for v in verdicts if v.get("met") is None)
    print("\n%d met, %d not met, %d undecided  (bar: >= 4/5)" % (met, not_met, unknown))
    for v in verdicts:
        if v.get("met") is not True:
            print("\n-- %s %s" % (v["cycle"], {False: "NOT MET", None: "UNDECIDED"}[v.get("met")]))
            print("   why: %s" % v.get("why", ""))
            print("   transcript:")
            for ln in (v.get("transcript") or "(none)").splitlines():
                print("     %s" % ln)

    out = {"model": judgemod.MODEL, "run": stamp, "ws": WS_URL,
           "note": ("Behaviour already in the prompt; this VERIFIES it. Scenarios and "
                    "criteria from lukas/bench/connection-eval-set.md. TTS-voiced, "
                    "hand-written, not real calls. Undecided never counts as met."),
           "counts": {"met": met, "not_met": not_met, "undecided": unknown},
           "verdicts": verdicts}
    io.open(os.path.join(outdir, "verdicts.json"), "w", encoding="utf-8").write(
        json.dumps(out, ensure_ascii=False, indent=1))
    print("\nstored: %s" % outdir)


if __name__ == "__main__":
    run()
