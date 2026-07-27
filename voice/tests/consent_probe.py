import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""#2775 C2 live: a trusted-device recipient with NO recorded consent gets a
one-time disclosure at greeting; the next utterance is captured as consent.
Runs INSIDE lukas-voice-staging."""
import asyncio, audioop, base64, json, os, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK
FP = str(uuid.uuid4())
VUID = str(uuid.uuid4())
TOK = uuid.uuid4().hex[:6]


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
        fid = (await c.post(f"{CP}/api/families", json={"name": f"Cons {TOK}"})).json()["family_id"]
        await c.post(f"{CP}/api/families/{fid}/persons", json={
            "name": f"Баба {TOK}", "is_care_recipient": True, "voice_uid": VUID, "language": "ru",
            "audio_password": f"lantern {TOK}"})
        # pre-trust the device (so it auto-identifies -> consent-needed path)
        await c.post(f"{CP}/api/voice/resolve-access", json={"fingerprint": VUID, "phrase": f"lantern {TOK}"})
        before = (await c.get(f"{CP}/api/families/{fid}")).json()
    disc0 = next(p["consent_disclosed"] for p in before["persons"] if p["voice_uid"] == VUID)
    print(f"VUID={VUID} consent_before={disc0}", flush=True)

    audio = await tts16("Say in Russian, warmly: Да, конечно, я согласна.")
    said = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": VUID, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "consent-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event" and m.get("text", "").startswith("heard:"):
                    said.append(m["text"])
        rxt = asyncio.create_task(rx())
        try:
            await asyncio.sleep(6)  # let the disclosure greeting play
            for _ in range(15):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            for i in range(0, len(audio), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(audio[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            for _ in range(60):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        except websockets.exceptions.ConnectionClosed:
            pass
        rxt.cancel()

    await asyncio.sleep(2)
    async with httpx.AsyncClient(timeout=15) as c:
        after = (await c.get(f"{CP}/api/families/{fid}")).json()
    p = next(x for x in after["persons"] if x["voice_uid"] == VUID)
    print("heard:", said, flush=True)
    ok = p["consent_disclosed"] and p.get("consent_text")
    print(f"\nC2 consent recorded live: {'PASS' if ok else 'FAIL'} "
          f"(disclosed={p['consent_disclosed']}, text={p.get('consent_text')!r})", flush=True)

asyncio.run(main())
