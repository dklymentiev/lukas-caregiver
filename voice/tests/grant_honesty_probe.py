# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Verify: fresh UNVERIFIED session -> say the password by voice (mid-session
grant, the bug path) -> ask for weather -> Lukas must honestly decline, not
invent. Runs INSIDE the staging voice container against the test recipient; the access
phrase comes from TEST_ACCESS_PHRASE."""
import os
import asyncio, audioop, base64, json, os, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CHUNK = 3200
SIL = b"\x00" * CHUNK
FP = str(uuid.uuid4())   # fresh device -> unverified at start


async def tts16(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}}}}}
    for _ in range(4):
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(url, json=body)
        try:
            pcm24 = base64.b64decode(r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
            return audioop.ratecv(pcm24, 2, 1, 24000, 16000, None)[0]
        except (KeyError, IndexError):
            await asyncio.sleep(1.5)
    raise RuntimeError("tts failed")


async def main():
    print(f"FP={FP} (fresh, unverified)", flush=True)
    a_pw = await tts16("Say in English, clearly: %s." % os.environ["TEST_ACCESS_PHRASE"])
    a_w = await tts16("Say in Russian: Погугли, какая завтра погода в Спрингфилд?")
    said = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": FP, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "grant-honesty", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event" and m.get("text", "").startswith("heard:"):
                    print("HEARD", m["text"][:60], flush=True)
        rxt = asyncio.create_task(rx())

        async def stream(pcm):
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)

        async def silence(n):
            for _ in range(n):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        try:
            await asyncio.sleep(4)
            await silence(20); await stream(a_pw); await silence(70)   # password -> grant
            await silence(10); await stream(a_w); await silence(90)    # weather ask
        except websockets.exceptions.ConnectionClosed:
            pass
        rxt.cancel()
    print("\n(check the fork log below for what Lukas SAID about weather)", flush=True)

asyncio.run(main())
