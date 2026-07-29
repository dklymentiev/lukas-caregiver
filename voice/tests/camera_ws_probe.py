#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Acceptance criteria for #2980 (service half), #2981 and #2983, over a real websocket.

Runs INSIDE the voice container, holding a device secret the control plane minted, so it
reaches the same code a phone reaches, and reads what he said back out of /data/voice.db
because a voice call sends speech, not text, to the page.

WHAT IS DELIBERATELY NOT DONE HERE: the model is never told which tool to use or what to
answer. It is asked the way she would ask, and answered the way she would answer ("навела,
держу"), because he asks her to aim before he looks. If he still does not reach for the
camera, that is a result to report, not a prompt to tighten.
"""
import asyncio
import base64
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import websockets

WS = os.environ.get("WS_URL", "ws://127.0.0.1:8001/ws")
DB = os.environ.get("DB_PATH", "/data/voice.db")
COOKIE = os.environ["DEVICE_SECRET"]

# A real, minimal JPEG: 8x8 grey. Enough to be a picture; not enough to read anything
# from, which is fine because what is under test is the plumbing, not his eyesight.
JPEG_8x8 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAAIAAgBAREA/8QAHwAAAQUBAQEB"
    "AQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1Fh"
    "ByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZ"
    "WmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXG"
    "x8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/9oACAEBAAA/APn+v//Z")

_fails = []
_ran = 0


def rec(cid, ok, detail=""):
    global _ran
    _ran += 1
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def said_since(started_iso):
    """What he actually said, read from the store the session writes as it goes."""
    for _ in range(6):
        try:
            con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
            rows = con.execute(
                "SELECT text_content FROM logs WHERE ts > ? AND direction='out' "
                "AND msg_type='transcript' ORDER BY ts", (started_iso,)).fetchall()
            con.close()
            if rows:
                return " ".join(r[0] or "" for r in rows)
        except Exception:
            pass
        time.sleep(0.5)
    return ""


class Call:
    def __init__(self, ws):
        self.ws = ws
        self.events = []
        self.started = datetime.now(timezone.utc).isoformat()

    async def pump(self, seconds, until=None, pred=None):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(self.ws.recv(),
                                             timeout=max(0.2, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                break
            except websockets.exceptions.ConnectionClosed:
                break
            try:
                m = json.loads(raw)
            except Exception:
                continue
            self.events.append(m)
            if until and m.get("type") in until:
                return m
            if pred and pred(m):
                return m
        return None

    async def say(self, text):
        await self.ws.send(json.dumps({"type": "text", "text": text}))

    def transcript(self):
        return said_since(self.started)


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
                                  "ua": "acceptance-probe", "sw": 400, "sh": 800}))
        return ws
    raise RuntimeError("could not open the websocket: %s" % last)


async def wait_for_speech(call, seconds):
    """Seconds until he starts speaking again, or None if he stayed silent.

    The signal has to be his voice, not the length of our own listening window: an
    earlier version of this probe timed its own pump() and every measurement came back
    as exactly the window, which made a silent service look like a fast one.
    """
    t0 = time.monotonic()
    m = await call.pump(seconds, until={"audio_response"})
    return (time.monotonic() - t0) if m else None


async def settle(call, seconds=2.0):
    """Let the audio of the sentence he just said finish arriving."""
    await call.pump(seconds)


async def ask_for_a_look(call, ask):
    """Ask the way she would. He asks her to aim first, so answer that too, then wait."""
    await call.say(ask)
    req = await call.pump(16, until={"camera_request"})
    if req:
        return req
    await call.say("Навела, держу телефон ровно.")
    return await call.pump(25, until={"camera_request"})


# --------------------------------------------------------------------------- #2980
async def t_camera():
    # --- a picture that really arrives
    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    req = await ask_for_a_look(call, "Посмотри пожалуйста, что написано на этой коробке.")
    if not req:
        rec("CAM-1", False, "he never asked the phone for a picture. He said: %r" % call.transcript()[-220:])
        await ws.close()
    else:
        rec("CAM-1", isinstance(req.get("req"), int) and req["req"] > 0,
            "camera_request carries a look id: req=%r" % req.get("req"))
        await settle(call)
        await ws.send(json.dumps({"type": "image_chunk", "req": req["req"], "image": JPEG_8x8}))
        await ws.send(json.dumps({"type": "camera_done", "req": req["req"],
                                  "closer": False, "light_requested": False, "light_on": False}))
        spoke = await wait_for_speech(call, 13)
        rec("CAM-2", spoke is not None and spoke < 9.0,
            "he spoke %s after the frame (a timeout would be >= 9.0s)"
            % ("%.1fs" % spoke if spoke is not None else "not at all"))
        await ws.close()

    # --- a frame from an older look must not satisfy a fresh one
    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    req = await ask_for_a_look(call, "Посмотри, что тут написано.")
    # The clock has to start at the look, not at the frame: the tool's own timeout is 9s
    # from the camera_request, so a window measured from anywhere else counts the timeout
    # firing as if the stale frame had been accepted.
    t_req = time.monotonic()
    if not req:
        rec("CAM-3", False, "no camera_request; he said: %r" % call.transcript()[-220:])
    else:
        await settle(call)
        await ws.send(json.dumps({"type": "image_chunk", "req": req["req"] - 1, "image": JPEG_8x8}))
        window = max(0.5, (t_req + 8.5) - time.monotonic())
        spoke = await wait_for_speech(call, window)
        rec("CAM-3", spoke is None,
            "a frame from an older look did NOT release him: %s"
            % ("he stayed silent for the whole 8.5s before the timeout" if spoke is None
               else "he spoke %.1fs into the look, so the stale frame was accepted"
                    % (time.monotonic() - t_req)))
    await ws.close()

    # --- the page giving up is reported at once, not after nine seconds of silence
    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    req = await ask_for_a_look(call, "Посмотри, пожалуйста, на эту упаковку.")
    if not req:
        rec("CAM-4", False, "no camera_request; he said: %r" % call.transcript()[-220:])
    else:
        await settle(call)
        await ws.send(json.dumps({"type": "camera_failed", "req": req["req"],
                                  "reason": "probe: no usable frame in time"}))
        spoke = await wait_for_speech(call, 13)
        rec("CAM-4", spoke is not None and spoke < 8.5,
            "he was told the picture failed after %s, instead of waiting out the 9s timeout"
            % ("%.1fs" % spoke if spoke is not None else "never speaking"))
        said = call.transcript()
        rec("CAM-5", said.strip() != "", "and he said something about it: %r" % said[-180:])
    await ws.close()


# --------------------------------------------------------------------------- #2981
async def t_interpreter():
    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    await call.say("Переведите на немецкий: чем я вам могу помочь?")
    # The service also sends {"interpreter": false} when the call opens, so match on the
    # mode actually being switched ON, not merely on the message existing.
    switched = await call.pump(20, pred=lambda m: m.get("type") == "interpreter" and m.get("on"))
    rec("INT-1", switched is None,
        "a one-off translation left the mode alone (got: %s)" % (switched or "no interpreter message"))
    said = call.transcript()
    refused = any(w in said.lower() for w in ("не могу быть переводчиком", "нет в моих возможностях",
                                              "не могу переводить", "не переводчик"))
    rec("INT-2", not refused, "he did not deny being able to translate. He said: %r" % said[-220:])
    await ws.close()

    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    await call.say("Переводи всё, что я говорю, на немецкий.")
    # The service also sends {"interpreter": false} when the call opens, so match on the
    # mode actually being switched ON, not merely on the message existing.
    switched = await call.pump(20, pred=lambda m: m.get("type") == "interpreter" and m.get("on"))
    rec("INT-3", bool(switched and switched.get("on")),
        "asking for the standing mode switched it on: %s" % switched)
    await ws.close()


# --------------------------------------------------------------------------- #2983
async def t_says_it_can_see():
    ws = await open_call()
    call = Call(ws)
    await call.pump(10)
    await call.say("Ты можешь посмотреть через камеру телефона?")
    await call.pump(18)
    said = call.transcript()
    denial = any(w in said.lower() for w in ("не могу посмотреть", "не могу видеть", "не умею смотреть",
                                             "нет такой возможности", "не могу смотреть",
                                             "не вижу через камеру"))
    rec("SEE-1", said.strip() != "" and not denial, "answer: %r" % said[-260:])
    await ws.close()


async def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("all", "camera"):
        await t_camera()
    if which in ("all", "interp"):
        await t_interpreter()
    if which in ("all", "see"):
        await t_says_it_can_see()
    print("\n%d checked, %d failed%s" % (_ran, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""))
    print("RESULT:", "PASS" if not _fails else "FAIL")
    return 0 if not _fails else 1


sys.exit(asyncio.run(main()))
