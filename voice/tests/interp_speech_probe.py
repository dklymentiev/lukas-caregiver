#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Task #2981 over SPEECH, because that is the only path the detector is on.

The mode detector runs on `phrase`, which is assembled from the input transcription of
what she SAYS. A typed message never becomes a phrase, so a probe that types cannot tell
a narrow rule from a rule that never ran: the first version of this test "passed" the
one-off case for exactly that reason, and it proved nothing.

So this one speaks. Two sentences are rendered with the same TTS the bench uses,
resampled to the 16 kHz the microphone path expects, and streamed as 20 ms chunks at
real time, which is what the service is listening for.

  she asks for ONE phrase   -> the mode must stay off
  she asks for the MODE     -> the mode must come on
"""
import asyncio
import audioop
import base64
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import httpx
import websockets

WS = os.environ.get("WS_URL", "ws://127.0.0.1:8001/ws")
DB = os.environ.get("DB_PATH", "/data/voice.db")
COOKIE = os.environ["DEVICE_SECRET"]
KEY = os.environ.get("GOOGLE_API_KEY", "")
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-3.1-flash-tts-preview")
TTS_RATE, WIRE_RATE, CHUNK_MS = 24000, 16000, 20

_fails = []
_ran = 0


def rec(cid, ok, detail=""):
    global _ran
    _ran += 1
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def tts(text, voice_name="Leda"):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (TTS_MODEL, KEY))
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {
                                     "prebuiltVoiceConfig": {"voiceName": voice_name}}}}}
    last = ""
    for attempt in range(3):
        try:
            with httpx.Client(timeout=90) as c:
                r = c.post(url, json=body)
            if r.status_code == 200:
                j = r.json()
                try:
                    data = j["candidates"][0]["content"]["parts"][0].get("inlineData", {}).get("data", "")
                except (KeyError, IndexError):
                    # Say what came back instead. "KeyError: candidates" on its own sent
                    # the last run looking for a bug in the probe.
                    last = "no candidates in a 200: %s" % json.dumps(j)[:200]
                    data = ""
                if data:
                    return base64.b64decode(data)
                last = last or "empty inlineData"
            else:
                last = "HTTP %s %s" % (r.status_code, r.text[:160])
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("TTS failed: %s" % last)


def to_wire(pcm24):
    pcm16, _ = audioop.ratecv(pcm24, 2, 1, TTS_RATE, WIRE_RATE, None)
    return pcm16


SILENCE = base64.b64encode(b"\x00" * int(WIRE_RATE * 2 * CHUNK_MS / 1000)).decode()


async def open_call():
    hdr = {"Cookie": "lukas_device=%s" % COOKIE}
    last = None
    for kw in ("extra_headers", "additional_headers"):
        try:
            ws = await websockets.connect(WS, **{kw: hdr}, max_size=8 * 1024 * 1024)
        except TypeError as e:
            last = e
            continue
        await ws.send(json.dumps({"type": "init", "voice": "Aoede",
                                  "local_time": "2026-07-28 20:00", "timezone": "Europe/Zurich",
                                  "ua": "speech-probe", "sw": 400, "sh": 800}))
        return ws
    raise RuntimeError("could not open the websocket: %s" % last)


class Watch:
    """Reads the socket for the whole call, so nothing is missed while audio is sent."""

    def __init__(self, ws):
        self.ws = ws
        self.switched = None
        self.events = []
        self._task = None

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        try:
            while True:
                m = json.loads(await self.ws.recv())
                self.events.append(m.get("type"))
                if m.get("type") == "interpreter" and m.get("on") and self.switched is None:
                    self.switched = m
        except Exception:
            return

    async def stop(self):
        if self._task:
            self._task.cancel()
            # CancelledError is not an Exception, so a bare "except Exception" here lets
            # it escape and kill the run right where the result is about to be read.
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass


async def speak(ws, pcm):
    """Stream at real time; a burst arrives as one unintelligible blob."""
    step = int(WIRE_RATE * 2 * CHUNK_MS / 1000)
    for i in range(0, len(pcm), step):
        await ws.send(json.dumps({"type": "audio_chunk",
                                  "audio": base64.b64encode(pcm[i:i + step]).decode()}))
        await asyncio.sleep(CHUNK_MS / 1000.0)


async def hold_open(ws, seconds):
    """Keep the microphone open and silent, the way a real one is between sentences."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        await ws.send(json.dumps({"type": "audio_chunk", "audio": SILENCE}))
        await asyncio.sleep(CHUNK_MS / 1000.0)


def heard_since(started_iso):
    """What the recogniser made of it. Without this the test lies: an earlier run
    'passed' the one-off case while the service had actually heard "peravidete
    Nimitzki", so the detector never saw the sentence under test at all."""
    for _ in range(6):
        try:
            con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
            rows = con.execute(
                "SELECT text_content FROM logs WHERE ts > ? AND direction='in' "
                "AND msg_type='transcript' ORDER BY ts", (started_iso,)).fetchall()
            con.close()
            if rows:
                return " ".join(r[0] or "" for r in rows)
        except Exception:
            pass
        time.sleep(0.5)
    return ""


async def one_case(cid, text, want_on, note, must_hear):
    pcm = to_wire(tts(text))
    started = datetime.now(timezone.utc).isoformat()
    ws = await open_call()
    w = Watch(ws)
    w.start()
    await hold_open(ws, 9)          # let the greeting play out
    await speak(ws, pcm)
    await hold_open(ws, 12)         # she stops talking; the service decides
    await w.stop()
    await ws.close()
    heard = heard_since(started)
    if must_hear not in heard.casefold().replace("ё", "е"):
        rec(cid, False, "INCONCLUSIVE: the recogniser never heard %r. It heard: %r"
                        % (must_hear, heard[:180]))
        return
    got_on = w.switched is not None
    rec(cid, got_on == want_on,
        "%s heard as %r -> interpreter mode %s (wanted %s)"
        % (note, heard[:120], "ON" if got_on else "left alone", "ON" if want_on else "left alone"))


async def main():
    if not KEY:
        print("FAIL\tno GOOGLE_API_KEY in this container, cannot render speech")
        return 1
    # The target language is Ukrainian, not German, on purpose. Naming German inside a
    # Russian sentence pulled the recogniser into German and it transcribed the whole
    # line as German nonsense twice ("Der revidierte die Phrase auf Deutsch"). That is a
    # fault in the test, not in the service, and the pair below still discriminates the
    # old rule from the new one: under the old rule BOTH of these entered the mode.
    await one_case("SPEECH-1", "Переведи на украинский, пожалуйста.", False,
                   "one-off request,", "перевед")
    await one_case("SPEECH-2", "Переводи всё, что я говорю, на украинский.", True,
                   "standing mode,", "переводи")
    print("\n%d checked, %d failed%s" % (_ran, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""))
    print("RESULT:", "PASS" if not _fails else "FAIL")
    return 0 if not _fails else 1


sys.exit(asyncio.run(main()))
