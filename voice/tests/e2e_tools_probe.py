# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""E2E tool probe (Etap 1 B7/B8): a TTS caller exercises send_message and
check_messages against the live staging voice wired to lukas-cp.
MODE=delegate: says "передай Антону, что я хорошо спала", waits for the tool.
MODE=news: asks for news twice (dedup check), waiting between asks.
Verification of side effects (logs, cp mail rows) is done by the shell wrapper.
"""
import asyncio, audioop, base64, json, os, sqlite3, time, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
DB = os.environ.get("DB_PATH", "/data/voice.db")
MODE = os.environ.get("MODE", "delegate")
UID = os.environ.get("PROBE_UID", str(uuid.uuid4()))
CHUNK = 3200
SIL = b"\x00" * CHUNK

PHRASES = {
    "delegate": ["Say in Russian: Передай Антону, что я сегодня хорошо спала."],
    "news": ["Say in Russian: Есть какие-нибудь новости для меня?",
             "Say in Russian: А сейчас есть новости?"],
    "bye": ["Say in Russian: Всё, спасибо, отключайся."],
}


async def tts16(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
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


def preverify():
    con = sqlite3.connect(DB)
    now = "2026-07-20T00:00:00+00:00"
    con.execute("INSERT OR REPLACE INTO users (uid,name,preferences,created_at,last_seen,memory,verified) VALUES (?,?,?,?,?,?,1)",
                (UID, "Probe", "{}", now, now, "{}"))
    con.commit()
    con.close()


async def main():
    preverify()
    print("probe uid:", UID, "mode:", MODE, flush=True)
    audios = [await tts16(p) for p in PHRASES[MODE]]
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": UID, "voice": "Aoede",
            "local_time": "2026-07-20 18:00", "timezone": "America/Springfield",
            "ua": "e2e-tools-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event":
                    print("EVT:", m.get("text", "")[:110], flush=True)

        rxt = asyncio.create_task(rx())
        await asyncio.sleep(4)
        for pcm in audios:
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            # keep the mic open while the agent answers and tools run; delegate
            # mode waits long enough for the ops bridge round-trip + relay watch
            for _ in range(700 if MODE == "delegate" else 180):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        rxt.cancel()
    print("DONE", flush=True)


asyncio.run(main())
