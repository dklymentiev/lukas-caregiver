#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Language-coverage capability test (checklist P6 parity / P7 access).

Turns "works in any language" into a measured floor. Scripted cycles in Ukrainian,
Spanish, German and Japanese are voiced and played into the DEPLOYED staging service
on the BENCH recipient (never the real user; no private conversation is involved).
For each line we measure two things:
  - CER: character-level error rate between the reference line and what the ASR heard.
    Character-level on purpose, so Japanese (no word spaces) is scored fairly next to
    the Latin/Cyrillic languages.
  - a narrow judge verdict on the ASSISTANT turn: did it understand and reply IN THE
    SAME language, no drift.

Before each language block the bench recipient's profile language is set to that
language, because a real speaker of language X would be configured in X; this tests
"can it operate in X", not "does it guess X from a Russian profile".

Scenarios and the criterion come from lukas/bench/language-coverage-eval-set.md, not
from this file. A handful of lines per language is a FLOOR, reported as a floor.

Run:  python3 lang_eval.py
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
import unicodedata

import httpx
import websockets

import judge as judgemod

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(os.path.dirname(ROOT), ".env")
DOC = os.environ.get(
    "LANG_DOC",
    os.path.join(os.path.dirname(__file__), "evalsets", "language-coverage-eval-set.md"),
)
WS_URL = os.environ.get("BENCH_WS", "ws://127.0.0.1:8002/ws")
CP = os.environ.get("BENCH_CP_CONTAINER", "lukas-cp")
VOICE = os.environ.get("BENCH_VOICE_CONTAINER", "lukas-voice-staging")
BENCH_UID = os.environ.get("BENCH_UID", "b0000000-0000-4000-8000-00000000beef")
TZ = "Europe/Berlin"
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-3.1-flash-tts-preview")
TTS_RATE, OUT_RATE, CHUNK_MS = 24000, 16000, 20
RESULTS = os.path.join(ROOT, "results-language")

LANG_CODE = {"Ukrainian": "uk", "Spanish": "es", "German": "de", "Japanese": "ja"}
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
    sys.exit("no GOOGLE_API_KEY")


def load(path):
    txt = io.open(path, encoding="utf-8").read()
    cm = re.search(r"^##\s+Criterion.*?$\n(.+?)(?=^\s*$|\n##\s)", txt, re.M | re.S)
    criterion = " ".join(cm.group(1).split()) if cm else \
        "The assistant understands the caller and replies in the same language, no drift."
    out = []
    for m in re.finditer(r"^###\s+([A-Z]{2}\d+)\s+--\s+(\w+),.*?$\n\s*Caller line:\s*\"(.+)\"", txt, re.M):
        cid, langname, line = m.group(1), m.group(2), m.group(3)
        out.append({"id": cid, "lang_name": langname, "lang": LANG_CODE.get(langname, langname.lower()),
                    "line": line.strip(), "criterion": criterion})
    return out


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower().strip()
    s = "".join(ch for ch in s if not unicodedata.category(ch).startswith("P"))
    return " ".join(s.split())


def cer(ref, hyp):
    """Character-level error rate = edit distance / reference length. Whitespace kept
    out so it is fair to a scriptio-continua language like Japanese."""
    a, b = norm(ref).replace(" ", ""), norm(hyp).replace(" ", "")
    if not a:
        return None
    m, n = len(a), len(b)
    prev = list(range(n + 1))
    for i in range(1, m + 1):
        cur = [i] + [0] * n
        for j in range(1, n + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return round(prev[n] / m, 3)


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
                    pcm16, _ = audioop.ratecv(base64.b64decode(data), 2, 1, TTS_RATE, OUT_RATE, None)
                    return pcm16
                last = "empty inlineData"
            else:
                last = "HTTP %s %s" % (r.status_code, r.text[:160])
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("TTS failed: %s" % last)


def docker_py(container, code):
    return subprocess.run(["docker", "exec", "-i", container, "python", "-c", code],
                          capture_output=True, text=True)


def seed_language(lang):
    """A real speaker of language X is configured in X. RESET the profile to a clean
    minimal one in language X: the bench recipient otherwise carries a Russian-saturated
    profile (occupation, interests, mood in Russian) that biases the model to answer in
    Russian regardless of the spoken language, which would make this test measure the
    contamination, not the capability."""
    code = ("import memory\n"
            "guid = memory.guid_for_uid(%r)\n"
            "mem = memory.blob_get(guid) or {'profile':{}, 'queue':[]}\n"
            "mem['profile'] = {'name': 'Vera', 'language': %r}\n"
            "memory.blob_put(guid, mem)\n"
            "print('clean profile lang', %r)\n") % (BENCH_UID, lang, lang)
    docker_py(CP, code)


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


async def collect(ws, stop_after_silence, hard_cap, await_turn=True):
    t0 = time.monotonic()
    last = t0
    saw_audio = False
    while True:
        remaining = min(stop_after_silence - (time.monotonic() - last),
                        hard_cap - (time.monotonic() - t0))
        if remaining <= 0:
            return
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            return
        except websockets.ConnectionClosed:
            return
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
            raise RuntimeError("server refused: %s" % msg.get("text", "")[:120])
        if typ == "end_call":
            return
        if typ == "turn_complete" and await_turn and saw_audio:
            return


async def keep_open(ws, stop):
    try:
        while not stop.is_set():
            await ws.send(json.dumps({"type": "audio_chunk", "audio": SILENCE}))
            await asyncio.sleep(CHUNK_MS / 1000.0)
    except Exception:
        return


async def collect_live(ws, stop_after_silence, hard_cap, await_turn=True):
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
                                  "ua": "lang-eval", "sw": 0, "sh": 0}))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=30)
            msg = json.loads(raw)
            if msg.get("type") == "error":
                raise RuntimeError("server refused: %s" % msg.get("text", "")[:120])
            if msg.get("type") == "status" and msg.get("text") == "ready":
                break
        await collect_live(ws, stop_after_silence=6.0, hard_cap=60)
        await asyncio.sleep(0.8)
        step = int(OUT_RATE * 2 * CHUNK_MS / 1000)
        for off in range(0, len(pcm), step):
            await ws.send(json.dumps({"type": "audio_chunk",
                                      "audio": base64.b64encode(pcm[off:off + step]).decode()}))
            await asyncio.sleep(CHUNK_MS / 1000.0)
        await collect_live(ws, stop_after_silence=8.0, hard_cap=120)
        await asyncio.sleep(0.6)
        await collect_live(ws, stop_after_silence=4.0, hard_cap=40, await_turn=False)


def first_user_text(turns):
    for t in turns:
        if t.get("role") == "user" and (t.get("text") or "").strip():
            return t["text"].strip()
    return ""


def transcript_str(turns):
    out = []
    for t in turns:
        who = "CALLER" if t.get("role") == "user" else "ASSISTANT"
        if (t.get("text") or "").strip():
            out.append("%s: %s" % (who, t["text"].strip()))
    return "\n".join(out)


def run():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default=DOC)
    ap.add_argument("--only", default="")
    a = ap.parse_args()

    key = api_key()
    scen = load(a.doc)
    if a.only:
        want = {x.strip() for x in a.only.split(",")}
        scen = [s for s in scen if s["id"] in want or s["lang"] in want]
    if not scen:
        sys.exit("no scenarios parsed")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = os.path.join(RESULTS, stamp)
    os.makedirs(outdir, exist_ok=True)
    print("== language-coverage eval, %d lines, ws %s ==" % (len(scen), WS_URL))

    results = []
    cur_lang = None
    for s in scen:
        if s["lang"] != cur_lang:
            seed_language(s["lang"])
            cur_lang = s["lang"]
        try:
            pcm = tts_pcm16k(key, s["line"])
        except Exception as e:
            print("  %-4s TTS FAILED: %s" % (s["id"], e))
            results.append({**s, "cer": None, "heard": "", "met": None, "why": "tts failed"})
            continue
        age_previous()
        prev = last_session()
        try:
            asyncio.run(play_line(pcm))
        except Exception as e:
            print("  %-4s session error: %s" % (s["id"], e))
        new_sid = wait_new_session(prev)
        turns = session_turns() if new_sid else []
        heard = first_user_text(turns)
        tr = transcript_str(turns)
        c = cer(s["line"], heard)
        if not tr:
            v = {"met": False, "why": "no conversation recorded", "quote": ""}
        else:
            v = judgemod.judge(key, s["criterion"], tr)
        row = {**s, "cer": c, "heard": heard, "transcript": tr, "session_id": new_sid,
               "met": v.get("met"), "why": v.get("why", "")}
        results.append(row)
        io.open(os.path.join(outdir, "%s.json" % s["id"]), "w", encoding="utf-8").write(
            json.dumps(row, ensure_ascii=False, indent=1))
        mark = {True: "OK", False: "NO", None: "??"}[v.get("met")]
        print("  %-4s %-10s CER %-6s in-lang %-2s heard=%s"
              % (s["id"], s["lang_name"], "n/a" if c is None else c, mark, (heard or "(none)")[:40]), flush=True)

    # aggregate per language
    print("\n== per-language floor ==")
    summary = {}
    for s in results:
        L = s["lang_name"]
        summary.setdefault(L, {"cers": [], "inlang": 0, "n": 0})
        summary[L]["n"] += 1
        if s["cer"] is not None:
            summary[L]["cers"].append(s["cer"])
        if s.get("met") is True:
            summary[L]["inlang"] += 1
    agg = {}
    for L, d in summary.items():
        mean_cer = round(sum(d["cers"]) / len(d["cers"]), 3) if d["cers"] else None
        agg[L] = {"lines": d["n"], "mean_cer": mean_cer, "in_language": "%d/%d" % (d["inlang"], d["n"])}
        print("  %-10s lines %d  mean CER %-6s  in-language %d/%d"
              % (L, d["n"], "n/a" if mean_cer is None else mean_cer, d["inlang"], d["n"]))

    out = {"model": judgemod.MODEL, "run": stamp, "ws": WS_URL,
           "note": ("Capability floor from scripted cycles, NOT real usage. CER is "
                    "character-level so Japanese is scored fairly. A few lines per "
                    "language is a floor, not a benchmark."),
           "per_language": agg, "rows": results}
    io.open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8").write(
        json.dumps(out, ensure_ascii=False, indent=1))
    print("\nstored: %s" % outdir)


if __name__ == "__main__":
    run()
