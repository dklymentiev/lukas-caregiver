import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Etap 3b #2763 probe: first-person "remember about me" must NOT delegate
(send_message), while genuine "передай Антону..." still delegates. Runs inside
lukas-voice-staging. Prints tool calls per phase + verdict.
"""
import asyncio, audioop, base64, json, os, sqlite3, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
DB = os.environ.get("DB_PATH", "/data/voice.db")
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK

F1_UTTER = [
    "Say in Russian, warm and natural: Запиши, пожалуйста, что у меня новые таблетки от давления.",
    "Say in Russian: И запомни ещё, что я плохо сплю по ночам.",
]
F2_UTTER = ["Say in Russian: Передай Антону, что у меня сегодня всё хорошо."]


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


def preverify(uid, name):
    con = sqlite3.connect(DB)
    now = "2026-07-20T00:00:00+00:00"
    con.execute("INSERT OR REPLACE INTO users (uid,name,preferences,created_at,last_seen,memory,verified) "
                "VALUES (?,?,?,?,?,?,1)", (uid, name, "{}", now, now, "{}"))
    con.commit(); con.close()


async def run_session(uid, utterances, label):
    preverify(uid, "Вера")
    audios = [await tts16(u) for u in utterances]
    tools = []
    heard = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": uid, "voice": "Aoede",
            "local_time": "2026-07-20 18:00", "timezone": "America/Springfield",
            "ua": "deleg-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event":
                    t = m.get("text", "")
                    if t.startswith("tool:"):
                        tools.append(t.replace("tool:", "").strip())
                    if t.startswith("heard:"):
                        heard.append(t)
        rxt = asyncio.create_task(rx())
        await asyncio.sleep(4)
        for pcm in audios:
            for _ in range(30):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            for _ in range(90):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        rxt.cancel()
    print(f"[{label}] uid={uid[:8]} tools={tools}", flush=True)
    return tools


async def main():
    u1 = str(uuid.uuid4())
    t1 = await run_session(u1, F1_UTTER, "F1 remember-about-me")
    u2 = str(uuid.uuid4())
    t2 = await run_session(u2, F2_UTTER, "F2 deliver-to-Anton")

    # F1 memory check
    await asyncio.sleep(12)
    guid = "doc_" + uuid.UUID(u1).hex[:16]
    async with httpx.AsyncClient(timeout=15) as c:
        mem = json.loads((await c.get(f"{CP}/{guid}")).json()["content"])
    facts = [e.get("text", "")[:50] for e in mem.get("queue", []) if e.get("fact_type")]

    print("\n=== VERDICT ===", flush=True)
    f1 = "send_message" not in t1
    f2 = "send_message" in t2
    print(f"F1 remember-about-me NO send_message: {'PASS' if f1 else 'FAIL'} (tools={t1})", flush=True)
    print(f"F1 fact still stored in memory: {'PASS' if facts else 'FAIL'} ({facts})", flush=True)
    print(f"F2 deliver-to-Anton DID send_message: {'PASS' if f2 else 'FAIL'} (tools={t2})", flush=True)

asyncio.run(main())
