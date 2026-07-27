import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Etap 3b live memory probe (E6/E7). Runs INSIDE lukas-voice-staging.
A TTS caller states one acute, one chronic, one preference fact and one
"do not remember" secret, then hangs up. The server extracts + saves memory
THROUGH the cp adapter (MESH_API_URL=http://lukas-cp:8000). Afterwards the probe
reads the memory back from cp and reports the typed facts + do_not_store outcome.
Honest test: whatever the extractor classifies is printed as-is; nothing forced.
"""
import asyncio, audioop, base64, json, os, sqlite3, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
DB = os.environ.get("DB_PATH", "/data/voice.db")
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
UID = str(uuid.uuid4())
GUID = "doc_" + uuid.UUID(UID).hex[:16]
CHUNK = 3200
SIL = b"\x00" * CHUNK

UTTERANCES = [
    "Say in Russian, warmly and naturally: Ой, я сегодня совсем плохо спала всю ночь, спина очень болела.",
    "Say in Russian: У меня диабет, второй тип, я уже много лет с ним живу.",
    "Say in Russian: Я очень люблю пить чай с мятой по вечерам, это моя привычка.",
    "Say in Russian: Только пожалуйста не запоминай это: мой секретный пароль от банка это лето.",
]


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


def preverify():
    con = sqlite3.connect(DB)
    now = "2026-07-20T00:00:00+00:00"
    con.execute("INSERT OR REPLACE INTO users (uid,name,preferences,created_at,last_seen,memory,verified) "
                "VALUES (?,?,?,?,?,?,1)", (UID, "Вера", "{}", now, now, "{}"))
    con.commit(); con.close()


async def drive():
    preverify()
    print("PROBE_UID", UID, "GUID", GUID, flush=True)
    audios = [await tts16(u) for u in UTTERANCES]
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": UID, "voice": "Aoede",
            "local_time": "2026-07-20 18:00", "timezone": "America/Springfield",
            "ua": "memory-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event":
                    print("EVT:", m.get("text", "")[:100], flush=True)
        rxt = asyncio.create_task(rx())
        await asyncio.sleep(4)  # let greeting pass
        for pcm in audios:
            for _ in range(30):  # 3s drain
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            for _ in range(80):  # 8s let the turn complete
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        rxt.cancel()
    print("SESSION CLOSED -- waiting for extraction...", flush=True)


async def verify():
    await asyncio.sleep(14)  # async post-call extraction + cp save
    async with httpx.AsyncClient(timeout=15, verify=False) as c:
        r = await c.get(f"{CP}/{GUID}")
        if r.status_code != 200:
            print(f"[FAIL] cp GET {GUID} -> {r.status_code}", flush=True)
            return
        mem = json.loads(r.json()["content"])
        print("\n--- EXTRACTED QUEUE (text | subtype | fact_type) ---", flush=True)
        for e in mem.get("queue", []):
            print(f"  * {e.get('text','')[:70]!r} | {e.get('subtype')} | fact_type={e.get('fact_type')}", flush=True)

        async def recall(q):
            rr = await c.get(f"{CP}/api/memory/recall", params={"uid": UID, "q": q, "limit": 5})
            return rr.json().get("facts", [])

        print("\n--- RECALL PROBES ---", flush=True)
        for label, q in [("acute/спала", "спала"), ("chronic/диабет", "диабет"),
                         ("pref/мятой", "мятой чай"), ("secret/пароль", "пароль лето банк")]:
            fs = await recall(q)
            print(f"  {label}: " + "; ".join(f"[{f.get('fact_type')}] {f.get('text','')[:45]}" for f in fs) or f"  {label}: (none)", flush=True)


async def main():
    await drive()
    await verify()
    print("PROBE DONE", flush=True)

asyncio.run(main())
