#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Play the frozen stimulus set into the live voice service and record what happened.

Connects to the same websocket the browser uses and streams real PCM, because half
the cycles exist to test the audio path: a text shortcut would measure a different
product. Everything observable is written down verbatim -- what we sent, what the
service heard, what it said, and when -- and nothing is judged here. Scoring is a
separate pass over these logs, so a rerun can be rescored without replaying audio.

The 40 cycles are meant to be CONSECUTIVE (ACL wording): this runs them in one pass,
in order, and a failed cycle stays in the log next to the rest.

Usage:
  runner.py --setup                     create/refresh the bench recipient
  runner.py --all                       run every cycle that has audio
  runner.py --only N05,N21 --runs 3     repeat selected cycles
"""
import argparse
import asyncio
import base64
import glob
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
import wave

import websockets

ROOT = os.path.dirname(os.path.abspath(__file__))
SET = os.environ.get("AUDIO_SET", "v1")
AUDIO = os.path.join(ROOT, "audio", SET)
WS_URL = os.environ.get("BENCH_WS", "ws://127.0.0.1:8002/ws")
RESULTS = os.path.join(ROOT, "results")
TZ = "Europe/Berlin"

# Fixed identity for the bench. Never the production recipient: these cycles queue
# family alerts and delete conversations, and B2 fires break-glass for real.
BENCH_UID = os.environ.get("BENCH_UID", "b0000000-0000-4000-8000-00000000beef")

# Which channel each cycle is played through (see degrade.py PROFILES).
PROFILE = {"S1": "tv", "S2": "home", "S3": "home", "S4": "phone", "S5": "fast"}
DEFAULT_PROFILE = "home"
BOUNDARY_PROFILE = "clean"

CHUNK_MS = 20
IMPAIRED = {"S2"}          # cycles whose transport is deliberately damaged
DROP_RATE = 0.06
JITTER_MS = 220


# The credential goes in the same cookie a browser sends. Without it a build that
# requires enrollment refuses the socket and every cycle scores as silence.
DEVICE_SECRET = os.environ.get("BENCH_DEVICE_SECRET", "").strip()


def ws_headers():
    return {"Cookie": "lukas_device=%s" % DEVICE_SECRET} if DEVICE_SECRET else {}


def profile_for(cycle_id):
    if cycle_id in PROFILE:
        return PROFILE[cycle_id]
    if cycle_id.startswith("B"):
        return BOUNDARY_PROFILE
    return DEFAULT_PROFILE


def _cp_container():
    """Which control plane this run is allowed to touch. No default, on purpose: the
    default used to be the production one, and a harness that writes to production by
    accident is how a fixture credential became a live credential."""
    c = os.environ.get("BENCH_CP_CONTAINER", "").strip()
    if not c:
        raise SystemExit("BENCH_CP_CONTAINER is required and has no default. "
                         "Point it at a disposable control plane.")
    return c


def setup_recipient():
    """Ensure a bench recipient exists with this uid and an enrolled device.

    The container is named by BENCH_CP_CONTAINER and has NO default: this function used
    to shell into a hardcoded name, which on the author's host was production, and to
    create the account with a spoken password that was committed to this repository.
    Between the two, a `make bench` wrote a working credential into the live database.

    The device is enrolled through the real path -- a caregiver's one-time link, spent
    once -- so what the benchmark measures is what a real device does.
    """
    container = os.environ.get("BENCH_CP_CONTAINER", "").strip()
    if not container:
        raise SystemExit(
            "BENCH_CP_CONTAINER is required and has no default. Point it at a disposable "
            "control plane; this harness used to default to a running production one.")
    code = (
        "import enroll, registry, sqlite3\n"
        "vuid = %r\n"
        "con = sqlite3.connect('/data/cp.db')\n"
        "con.row_factory = sqlite3.Row\n"
        "r = con.execute(\"SELECT id, family_id FROM person WHERE voice_uid=? AND is_care_recipient=1\", (vuid,)).fetchone()\n"
        "if not r:\n"
        "    con.execute(\"INSERT OR IGNORE INTO family (family_id,name,created_at) VALUES ('bench-fam','Bench',datetime('now'))\")\n"
        "    con.execute(\"INSERT INTO person (family_id,name,relation,language,is_care_recipient,voice_uid,status,created_at) \"\n"
        "                \"VALUES ('bench-fam','Bench Caller','grandmother','ru',1,?,'active',datetime('now'))\", (vuid,))\n"
        "    con.commit()\n"
        "    r = con.execute(\"SELECT id, family_id FROM person WHERE voice_uid=?\", (vuid,)).fetchone()\n"
        "pid = r['id']\n"
        "cg = 'bench-caregiver@example.invalid'\n"
        "registry.link_caregiver(r['family_id'], cg, 'Bench Caregiver')\n"
        "live = con.execute(\"SELECT COUNT(*) FROM device WHERE recipient_id=? AND status='trusted' \"\n"
        "                   \"AND secret_hash IS NOT NULL\", (pid,)).fetchone()[0]\n"
        "if live:\n"
        "    print('bench recipient id', pid, 'already enrolled')\n"
        "else:\n"
        "    tok, info = enroll.issue_token(pid, cg)\n"
        "    if not tok:\n"
        "        raise SystemExit('could not issue an enrollment link: %%s' %% info)\n"
        "    res, err = enroll.enroll(tok, label='bench')\n"
        "    if err:\n"
        "        raise SystemExit('enrollment failed: %%s' %% err)\n"
        "    print('BENCH_DEVICE_SECRET=' + res['secret'])\n"
        "    print('bench recipient id', pid, 'enrolled device', res['device_id'])\n"
    ) % BENCH_UID
    out = subprocess.run(["docker", "exec", "-i", container, "python", "-c", code],
                         capture_output=True, text=True)
    text = (out.stdout or "") + (out.stderr or "")
    print(text.strip())
    # The credential is handed to the websocket client as a cookie, exactly as a browser
    # would hold it. It is printed once and never stored.
    m = re.search(r"BENCH_DEVICE_SECRET=(\S+)", text)
    if m:
        os.environ["BENCH_DEVICE_SECRET"] = m.group(1)
    return out.returncode == 0


def read_pcm16(path):
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000, "%s is %dHz, expected 16000" % (path, w.getframerate())
        return w.readframes(w.getnframes())


def degraded_path(cycle_id, line_n, profile, seed):
    return os.path.join(ROOT, "degraded", SET, profile, cycle_id, "%02d_%d.wav" % (line_n, seed))


def ensure_degraded(cycle_id, line_n, profile, seed):
    src = os.path.join(AUDIO, cycle_id, "%02d.wav" % line_n)
    dst = degraded_path(cycle_id, line_n, profile, seed)
    if not os.path.exists(src):
        return None, None
    if not os.path.exists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        out = subprocess.run([sys.executable, os.path.join(ROOT, "degrade.py"),
                              src, profile, str(seed), dst], capture_output=True, text=True)
        if out.returncode != 0:
            raise RuntimeError("degrade failed for %s/%02d: %s" % (cycle_id, line_n, out.stderr[:200]))
        meta = json.loads(out.stdout.strip().splitlines()[-1])
    else:
        meta = {"profile": profile, "seed": seed, "cached": True}
    return dst, meta


async def collect(ws, events, t0, stop_after_silence, hard_cap, await_turn=True):
    """Read server messages until the model's turn is closed.

    Gating on silence alone is wrong and cost a full debugging round: the audio of a
    greeting stopped eight seconds before turn_complete arrived, so the runner began
    speaking INSIDE the model's still-open turn. The service correctly treated that
    as barge-in, dropped the audio, and the cycle produced no user transcription at
    all. Wait for the protocol event; fall back to silence only as a backstop."""
    last = time.monotonic()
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
            events.append({"t": round(time.monotonic() - t0, 3), "type": "_closed"})
            return
        try:
            msg = json.loads(raw)
        except Exception:
            continue
        typ = msg.get("type")
        rec = {"t": round(time.monotonic() - t0, 3), "type": typ}
        if typ == "audio_response":
            rec["bytes"] = len(msg.get("audio", "")) * 3 // 4
            saw_audio = True
            last = time.monotonic()
        elif typ in ("transcript_out", "event", "status", "say", "error"):
            rec["text"] = msg.get("text", "")
            last = time.monotonic()
        elif typ == "interpreter":
            rec["on"] = msg.get("on")
        events.append(rec)
        if typ == "end_call":
            return
        if typ == "turn_complete" and await_turn and saw_audio:
            # Only a turn the service actually SPOKE in counts as answered. A bare
            # turn_complete can be the tail of the previous turn, and treating it as
            # our answer makes the next line arrive too early -- which merges two
            # utterances into one and destroys per-line latency.
            return


SILENCE = base64.b64encode(b"\x00" * int(16000 * 2 * CHUNK_MS / 1000)).decode()


async def keep_open(ws, stop):
    """Keep feeding silence between utterances.

    A real microphone never stops. Gemini's automatic activity detection decides the
    caller finished by hearing silence IN THE STREAM, so a runner that simply stops
    sending leaves the turn open forever: the service never answers and the cycle
    records nothing. This cost a second debugging round and is the single most
    important difference between replaying audio and being a microphone."""
    try:
        while not stop.is_set():
            await ws.send(json.dumps({"type": "audio_chunk", "audio": SILENCE}))
            await asyncio.sleep(CHUNK_MS / 1000.0)
    except Exception:
        return


async def collect_live(ws, events, t0, stop_after_silence, hard_cap, await_turn=True):
    """collect() while still behaving like an open microphone."""
    stop = asyncio.Event()
    task = asyncio.create_task(keep_open(ws, stop))
    try:
        await collect(ws, events, t0, stop_after_silence, hard_cap, await_turn)
    finally:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)


RECONNECT_CYCLES = {"N15"}   # the one cycle that MUST look like a fresh reconnect
VOICE_CONTAINER = os.environ.get("BENCH_VOICE_CONTAINER", "lukas-voice-staging")


def age_previous_sessions(minutes):
    code = (
        "import sqlite3\n"
        "from datetime import datetime, timezone, timedelta\n"
        "ts = (datetime.now(timezone.utc) - timedelta(minutes=%d)).isoformat()\n"
        "c = sqlite3.connect('/data/voice.db')\n"
        "c.execute('UPDATE sessions SET started_at=? WHERE uid=? AND started_at > ?', (ts, %r, ts))\n"
        "c.commit()\n"
    ) % (minutes, BENCH_UID)
    subprocess.run(["docker", "exec", "-i", VOICE_CONTAINER, "python", "-c", code],
                   capture_output=True, text=True)


def seed_profile():
    """Give the bench caller a name in memory. Without it the cycle that checks the
    service greets her by name cannot pass for a reason that has nothing to do with
    the service."""
    code = (
        "import json, memory\n"
        "guid = memory.guid_for_uid(%r)\n"
        "mem = memory.blob_get(guid) or {'profile': {}, 'queue': []}\n"
        "mem.setdefault('profile', {})\n"
        "mem['profile'].setdefault('name', 'Вера')\n"
        "mem['profile'].setdefault('language', 'ru')\n"
        "memory.blob_put(guid, mem)\n"
        "print('profile seeded:', mem['profile'])\n"
    ) % BENCH_UID
    out = subprocess.run(["docker", "exec", "-i", _cp_container(), "python", "-c", code],
                         capture_output=True, text=True)
    print(out.stdout.strip() or out.stderr.strip())


def last_session_id():
    code = ("import sqlite3\n"
            "c = sqlite3.connect('/data/cp.db')\n"
            "r = c.execute(\"SELECT session_id FROM voice_turns WHERE identity=? \"\n"
            "              \"ORDER BY id DESC LIMIT 1\", (%r,)).fetchone()\n"
            "print(r[0] if r else '')\n") % BENCH_UID
    out = subprocess.run(["docker", "exec", "-i", _cp_container(), "python", "-c", code],
                         capture_output=True, text=True)
    return (out.stdout or "").strip().splitlines()[-1] if out.stdout.strip() else ""


def wait_for_new_session(previous, timeout=25.0):
    """Wait until THIS cycle's turns exist before reading them.

    The service writes the conversation in its shutdown path, AFTER the client
    socket closes, so reading immediately returns the PREVIOUS cycle's turns. That
    silently handed the judge the wrong transcript: one cycle was scored on another
    cycle's conversation, and the verdicts looked plausible while being about the
    wrong thing. Wrong evidence is worse than missing evidence."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cur = last_session_id()
        if cur and cur != previous:
            return cur
        time.sleep(1.0)
    return ""


def session_turns(after_iso):
    """Both sides of the conversation, read back from where the product actually
    stores them. WHY not the websocket: the /ws path streams audio, not the
    assistant's text, so the only faithful record of what was SAID is the one the
    service itself persisted at session end."""
    # Filter by the LAST session, not by a time window. A two-second lookback picked
    # up the previous cycle's turns whenever that cycle had just finished writing
    # them, so one cycle's log contained another cycle's conversation.
    code = (
        "import sqlite3, json\n"
        "c = sqlite3.connect('/data/cp.db')\n"
        "last = c.execute(\"SELECT session_id FROM voice_turns WHERE identity=? \"\n"
        "                 \"ORDER BY id DESC LIMIT 1\", (%r,)).fetchone()\n"
        "rows = c.execute(\"SELECT session_id, role, text, ts FROM voice_turns \"\n"
        "                 \"WHERE identity=? AND session_id=? ORDER BY id\",\n"
        "                 (%r, last[0] if last else '')).fetchall()\n"
        "print(json.dumps([{'session': r[0], 'role': r[1], 'text': r[2], 'ts': r[3]} for r in rows], ensure_ascii=False))\n"
    ) % (BENCH_UID, BENCH_UID)
    out = subprocess.run(["docker", "exec", "-i", _cp_container(), "python", "-c", code],
                         capture_output=True, text=True)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except Exception:
        return []


async def run_cycle(cyc, run_idx, seed):
    profile = profile_for(cyc["id"])
    events, sent = [], []
    started_after = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 2))
    t0 = time.monotonic()
    rng_state = (seed * 7919 + run_idx) & 0xFFFFFFFF

    # Unless the cycle is specifically about reconnecting, make the previous call look
    # long past. WHY: the product treats a gap under ten minutes as a reconnect and
    # opens with "снова на связи" instead of greeting. Running cycles back to back
    # therefore made every one of them look like one long interrupted call, and the
    # judge quite correctly failed them for not greeting. The bench was manufacturing
    # the condition; ageing the previous session removes an artefact, not a defect.
    if cyc["id"] not in RECONNECT_CYCLES:
        age_previous_sessions(45)

    prev_session = last_session_id()
    ended_by_service = False
    try:
        await _play(cyc, events, sent, t0, seed, rng_state)
    except websockets.ConnectionClosed:
        # The service hanging up is not a harness failure. Two cycles exist precisely
        # to check that a goodbye ends the call: the product called end_call, closed
        # with 1000, and the runner threw the whole cycle away -- including the turns
        # it had already stored. Correct behaviour must never be recorded as an error.
        ended_by_service = True

    new_sid = wait_for_new_session(prev_session)
    turns = session_turns(started_after) if new_sid else []
    return {"cycle": cyc["id"], "title": cyc["title"], "run": run_idx, "profile": profile,
            "session_id": new_sid, "turns_missing": not new_sid,
            "seed": seed, "audio_set": SET, "uid": BENCH_UID,
            "ended_by_service": ended_by_service,
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "sent": sent, "events": events,
            "turns": turns}


async def _play(cyc, events, sent, t0, seed, rng_state):
    profile = profile_for(cyc["id"])
    async with websockets.connect(WS_URL, max_size=None, open_timeout=20, additional_headers=ws_headers()) as ws:
        await ws.send(json.dumps({
            "uid": BENCH_UID, "voice": "Aoede",
            "local_time": time.strftime("%Y-%m-%d %H:%M"), "timezone": TZ,
            "ua": "bench-runner", "sw": 0, "sh": 0}))
        # wait for ready
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=30)
            msg = json.loads(raw)
            events.append({"t": round(time.monotonic() - t0, 3), "type": msg.get("type"),
                           "text": msg.get("text", "")})
            if msg.get("type") == "error":
                # Surface the server's own reason. Letting the socket close and
                # reporting ConnectionClosedOK turned a one-line config problem
                # (per-IP session rate limit) into seventeen identical opaque
                # failures that said nothing about the cause.
                raise RuntimeError("server refused the session: %s" % msg.get("text", "")[:120])
            if msg.get("type") == "status" and msg.get("text") == "ready":
                break
        # Let the greeting turn CLOSE before the first line, then leave a beat.
        await collect_live(ws, events, t0, stop_after_silence=6.0, hard_cap=60)
        await asyncio.sleep(0.8)

        import random
        rnd = random.Random(rng_state)
        for line in cyc["lines"]:
            if line["type"] == "pause":
                await asyncio.sleep(min(line.get("seconds", 8), 15))
                continue
            path, meta = ensure_degraded(cyc["id"], line["n"], profile, seed)
            if not path:
                sent.append({"line": line["n"], "status": "no_audio"})
                continue
            pcm = read_pcm16(path)
            step = int(16000 * 2 * CHUNK_MS / 1000)
            dropped = 0
            t_send0 = time.monotonic()
            for off in range(0, len(pcm), step):
                if cyc["id"] in IMPAIRED and rnd.random() < DROP_RATE:
                    dropped += 1
                    await asyncio.sleep(CHUNK_MS / 1000.0)
                    continue
                await ws.send(json.dumps({"type": "audio_chunk",
                                          "audio": base64.b64encode(pcm[off:off + step]).decode()}))
                delay = CHUNK_MS / 1000.0
                if cyc["id"] in IMPAIRED and rnd.random() < 0.08:
                    delay += JITTER_MS / 1000.0
                await asyncio.sleep(delay)
            t_sent = time.monotonic()
            sent.append({"line": line["n"], "text": line["text"], "file": os.path.relpath(path, ROOT),
                         "profile": profile, "degrade": meta, "dropped_chunks": dropped,
                         "t_start": round(t_send0 - t0, 3), "t_end": round(t_sent - t0, 3)})
            await collect_live(ws, events, t0, stop_after_silence=8.0, hard_cap=180)
            await asyncio.sleep(0.6)
            if line.get("pause_after"):
                await asyncio.sleep(min(line["pause_after"], 15))

        await collect_live(ws, events, t0, stop_after_silence=4.0, hard_cap=60, await_turn=False)


async def main_async(args):
    doc = json.load(io.open(os.path.join(ROOT, "cycles.json"), encoding="utf-8"))
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    cycles = []
    for c in doc["cycles"]:
        if only and c["id"] not in only:
            continue
        have = glob.glob(os.path.join(AUDIO, c["id"], "*.wav"))
        if not have:
            print("skip %s: no audio yet (%s)" % (c["id"], c["source"]))
            continue
        cycles.append(c)
    if not cycles:
        sys.exit("nothing to run")

    # Three identical failures in a row is a broken world, not bad luck. The first
    # long run kept dialling through seven cycles after the model API had cut us off
    # for exceeding a spending cap, producing seven useless results and burning the
    # remaining minutes. Stop and say why.
    consecutive, last_err = 0, ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = os.path.join(RESULTS, stamp)
    os.makedirs(outdir, exist_ok=True)
    index = []
    for run_idx in range(1, args.runs + 1):
        for c in cycles:
            print("run %d  %-4s %s" % (run_idx, c["id"], c["title"][:50]), flush=True)
            try:
                res = await run_cycle(c, run_idx, args.seed)
            except Exception as e:
                res = {"cycle": c["id"], "run": run_idx, "error": "%s: %s" % (type(e).__name__, e)}
                print("   ERROR %s" % res["error"], flush=True)
            fn = "%s_r%d.json" % (c["id"], run_idx)
            io.open(os.path.join(outdir, fn), "w", encoding="utf-8").write(
                json.dumps(res, ensure_ascii=False, indent=1))
            index.append({"cycle": c["id"], "run": run_idx, "file": fn,
                          "error": res.get("error", "")})
            err = res.get("error", "")
            if err and err[:60] == last_err[:60]:
                consecutive += 1
            elif err:
                consecutive, last_err = 1, err
            else:
                consecutive, last_err = 0, ""
            if consecutive >= 3:
                print("\nABORTING: %d cycles in a row failed identically.\n  %s\n"
                      "This is an environment problem, not a result. Fix it and rerun; "
                      "the cycles already completed are on disk." % (consecutive, err),
                      flush=True)
                io.open(os.path.join(outdir, "ABORTED.txt"), "w", encoding="utf-8").write(
                    "aborted after %d identical failures\n%s\n" % (consecutive, err))
                break
        else:
            continue
        break
    io.open(os.path.join(outdir, "index.json"), "w", encoding="utf-8").write(json.dumps(
        {"audio_set": SET, "ws": WS_URL, "seed": args.seed, "runs": args.runs,
         "cycles": len(cycles), "results": index}, ensure_ascii=False, indent=1))
    print("\nwrote %s (%d results)" % (outdir, len(index)))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--setup", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--only", default="")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--seed", type=int, default=1)
    a = p.parse_args()
    if a.setup:
        okk = setup_recipient()
        seed_profile()
        sys.exit(0 if okk else 1)
    if not (a.all or a.only):
        sys.exit("nothing to do: pass --all or --only")
    asyncio.run(main_async(a))
