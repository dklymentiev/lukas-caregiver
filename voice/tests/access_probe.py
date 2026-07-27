# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Access-phrase probe: NEW unverified uid speaks the phrase (TTS); expects the
deterministic server-side grant (works with thinking disabled). Etap 0."""
import asyncio, audioop, base64, json, os, sqlite3, time, uuid
import httpx, websockets
KEY = os.environ["GOOGLE_API_KEY"]; PHRASE = os.environ["LUKAS_ACCESS_PHRASE"]
DB = os.environ.get("DB_PATH", "/data/voice.db"); UID = str(uuid.uuid4())
CHUNK = 3200; SIL = b"\x00" * CHUNK
async def tts16(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}], "generationConfig": {"responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}}
    for a in range(4):
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(url, json=body)
        try:
            pcm24 = base64.b64decode(r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
            return audioop.ratecv(pcm24, 2, 1, 24000, 16000, None)[0]
        except (KeyError, IndexError):
            await asyncio.sleep(1.5)
    raise RuntimeError("tts failed")
async def main():
    pcm = await tts16("Say in Russian: " + PHRASE)
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": UID, "voice": "Aoede", "local_time": "2026-07-20 17:00",
            "timezone": "America/Springfield", "ua": "access-probe", "sw": 800, "sh": 600}))
        async def rx():
            async for raw in ws:
                pass
        rxt = asyncio.create_task(rx())
        await asyncio.sleep(4)
        for i in range(0, len(pcm), CHUNK):
            await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
            await asyncio.sleep(0.1)
        for _ in range(80):
            await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
            await asyncio.sleep(0.1)
        rxt.cancel()
    con = sqlite3.connect(DB)
    v = con.execute("SELECT verified FROM users WHERE uid=?", (UID,)).fetchone()
    con.close()
    print("VERDICT:", "PASS verified=1" if v and v[0] == 1 else f"FAIL verified={v}")
asyncio.run(main())
