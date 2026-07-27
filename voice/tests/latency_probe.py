# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Turn-latency probe (Etap 0): measures end-of-user-speech -> first audio byte
of the answer, over N short questions. Pre-verifies its uid straight in the DB
so the access-phrase flow does not interfere. Run inside the container."""
import asyncio, audioop, base64, json, os, sqlite3, time, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
DB = os.environ.get("DB_PATH", "/data/voice.db")
UID = str(uuid.uuid4())
QUESTIONS = [
    "Say in Russian: Сколько будет два плюс два?",
    "Say in Russian: Какой сегодня день недели?",
    "Say in Russian: Как тебя зовут?",
]
CHUNK = 3200
SIL = b"\x00" * CHUNK

async def tts16(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}}
    for a in range(4):
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(url, json=body)
        d = r.json()
        try:
            pcm24 = base64.b64decode(d["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
            return audioop.ratecv(pcm24, 2, 1, 24000, 16000, None)[0]
        except (KeyError, IndexError):
            await asyncio.sleep(1.5)
    raise RuntimeError("tts failed")

def preverify():
    con = sqlite3.connect(DB)
    now = "2026-07-20T00:00:00+00:00"
    con.execute("INSERT OR REPLACE INTO users (uid,name,preferences,created_at,last_seen,memory,verified) VALUES (?,?,?,?,?,?,1)",
                (UID, "Probe", "{}", now, now, "{}"))
    con.commit(); con.close()

async def main():
    preverify()
    print("uid", UID[:8], "verified; tts prep...", flush=True)
    audios = [await tts16(q) for q in QUESTIONS]
    lats = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        _model = os.environ.get("PROBE_MODEL", "")
        await ws.send(json.dumps({"uid": UID, "voice": "Aoede", **({"model": _model} if _model else {}),
            "local_time": "2026-07-20 16:30", "timezone": "America/Springfield",
            "ua": "latency-probe", "sw": 800, "sh": 600}))
        state = {"speech_end": None, "armed": False, "got": asyncio.Event()}

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "audio_response" and state["armed"]:
                    lat = time.monotonic() - state["speech_end"]
                    lats.append(lat)
                    print(f"  turn {len(lats)}: first audio {lat:.2f}s after speech end", flush=True)
                    state["armed"] = False
                    state["got"].set()

        rxt = asyncio.create_task(rx())
        await asyncio.sleep(3)  # let greeting pass
        for idx, pcm in enumerate(audios):
            # drain greeting/previous audio: wait 6s silence stream
            for _ in range(40):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            state["speech_end"] = time.monotonic()
            state["armed"] = True
            state["got"].clear()
            # keep mic open with silence while waiting
            t_wait = time.monotonic()
            while not state["got"].is_set() and time.monotonic() - t_wait < 40:
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            if not state["got"].is_set():
                print(f"  turn {idx+1}: NO AUDIO within 40s", flush=True)
                lats.append(99.0)
        rxt.cancel()
    if lats:
        s = sorted(lats)
        print(f"RESULT: n={len(lats)} lats={[round(x,2) for x in lats]} p50={s[len(s)//2]:.2f}s", flush=True)

asyncio.run(main())
