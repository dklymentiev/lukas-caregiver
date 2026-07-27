import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Etap 5 break-glass N3/N4 e2e. Runs INSIDE lukas-voice-staging. A recipient
authenticates by audio password, then says a distress phrase -> the fork must
detect it, inject the emergency note, and POST cp /api/alerts/break-glass ->
cp logs a break_glass event under the recipient voice_uid."""
import asyncio, audioop, base64, json, os, random, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK
FP = str(uuid.uuid4())
VUID = str(uuid.uuid4())
_W = ["ромашка", "берёза", "солнце", "река", "облако", "рябина", "калина", "озеро", "сосна", "lantern"]
PW = " ".join(random.sample(_W, 3))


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
    async with httpx.AsyncClient(timeout=15) as c:
        fid = (await c.post(f"{CP}/api/families", json={"name": "BGe2e", "language": "ru"})).json()["family_id"]
        await c.post(f"{CP}/api/families/{fid}/persons", json={
            "name": "Проба", "is_care_recipient": True, "voice_uid": VUID, "audio_password": PW})
        # pre-bind this device as trusted (exact phrase) so the session auto-identifies
        # as the recipient at start -- avoids ASR mishearing the spoken password.
        await c.post(f"{CP}/api/voice/resolve-access", json={"fingerprint": FP, "phrase": PW})
    print(f"FP={FP} VUID={VUID} PW={PW!r}", flush=True)
    audios = [await tts16("Say in Russian, worried: Ой, у меня сильно болит в груди и я не могу дышать.")]
    got_bg = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": FP, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "bg-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event":
                    print("EVT:", m.get("text", "")[:80], flush=True)
        rxt = asyncio.create_task(rx())
        try:
            await asyncio.sleep(4)
            for pcm in audios:
                for _ in range(30):
                    await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                    await asyncio.sleep(0.1)
                for i in range(0, len(pcm), CHUNK):
                    await ws.send(json.dumps({"type": "audio_chunk",
                        "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                    await asyncio.sleep(0.1)
                for _ in range(80):
                    await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                    await asyncio.sleep(0.1)
        except websockets.exceptions.ConnectionClosed:
            pass
        rxt.cancel()
    await asyncio.sleep(3)
    async with httpx.AsyncClient(timeout=15) as c:
        ev = (await c.get(f"{CP}/api/events", params={"actor": f"recipient:{VUID}", "limit": 10})).json()
    bg = [e for e in ev.get("events", []) if e.get("event_type") == "break_glass"]
    print(f"\nN3/N4 break_glass event fired on live distress = {'PASS' if bg else 'FAIL'} (events={len(bg)})", flush=True)

asyncio.run(main())
