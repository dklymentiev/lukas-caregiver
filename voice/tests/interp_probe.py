import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""#2778 I4/I5/I6 live: enter interpreter mode by voice, two-way translate, exit
by voice. Runs INSIDE lukas-voice-staging. Checks log INTERPRETER ON/OFF +
client interpreter events + the translations."""
import asyncio, audioop, base64, json, os, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK
FP = str(uuid.uuid4())
VUID = str(uuid.uuid4())
TOK = uuid.uuid4().hex[:6]

UTTER = [
    "Say in Russian: Переводи, пожалуйста, всё что я скажу, на английский.",
    "Say in Russian, as a patient to a doctor: Здравствуйте, доктор, у меня сильно болит спина.",
    "Say in English, as a doctor: Please take this medicine twice a day after meals.",
    "Say in Russian, firmly: Всё, спасибо, хватит переводить.",
]


async def tts16(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}}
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
        fid = (await c.post(f"{CP}/api/families", json={"name": f"Int {TOK}"})).json()["family_id"]
        await c.post(f"{CP}/api/families/{fid}/persons", json={
            "name": f"Баба {TOK}", "is_care_recipient": True, "voice_uid": VUID, "language": "ru",
            "audio_password": f"lantern {TOK}", "consent_disclosed": True})
        await c.post(f"{CP}/api/voice/resolve-access", json={"fingerprint": VUID, "phrase": f"lantern {TOK}"})
    print(f"VUID={VUID}", flush=True)
    audios = [await tts16(u) for u in UTTER]
    events = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": VUID, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "interp-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "interpreter":
                    events.append(("indicator", m.get("on"), m.get("lang")))
                    print(f"CLIENT interpreter -> on={m.get('on')} lang={m.get('lang')}", flush=True)
        rxt = asyncio.create_task(rx())
        try:
            await asyncio.sleep(5)  # let consent/greeting pass
            for pcm in audios:
                for _ in range(25):
                    await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                    await asyncio.sleep(0.1)
                for i in range(0, len(pcm), CHUNK):
                    await ws.send(json.dumps({"type": "audio_chunk",
                        "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                    await asyncio.sleep(0.1)
                for _ in range(70):
                    await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                    await asyncio.sleep(0.1)
        except websockets.exceptions.ConnectionClosed:
            pass
        rxt.cancel()
    print("indicator events:", events, flush=True)

asyncio.run(main())
