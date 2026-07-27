import os
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Etap 5 sub-4 voice-gate probe (H1/H2/H3). Runs inside lukas-voice-staging
(VOICE_ACCESS_MODE=registry). Registers a fresh recipient in cp, then drives two
voice sessions from the SAME browser fingerprint: session 1 authenticates by
audio password (binds the device, memory lands under voice_uid); session 2 is
auto-identified by the trusted device with NO password (ledger P10)."""
import asyncio, audioop, base64, json, os, uuid, random
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK
FP = str(uuid.uuid4())                 # browser id = device fingerprint
VUID = str(uuid.uuid4())               # recipient's stable voice identity
# Audio password must be pronounceable (TTS/ASR-friendly) AND unique per run:
# 3 common Russian nature words -> ~1e5 combos, collision-safe across test runs.
_WORDS = ["ромашка", "берёза", "солнце", "река", "облако", "ветер", "камень",
          "поле", "звезда", "рябина", "калина", "озеро", "сосна", "радуга", "lantern"]
PW = " ".join(random.sample(_WORDS, 3))
def guid(u): return "doc_" + uuid.UUID(u).hex[:16]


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


async def session(uid, utterances):
    audios = [await tts16(u) for u in utterances]
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": uid, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "reg-probe", "sw": 800, "sh": 600}))
        heard = []

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event" and m.get("text", "").startswith("heard:"):
                    heard.append(m["text"])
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
            pass   # agent may end the call; that is fine, memory still extracts
        rxt.cancel()
    return heard


async def main():
    async with httpx.AsyncClient(timeout=15) as c:
        fid = (await c.post(f"{CP}/api/families", json={"name": "ProbeFam", "language": "ru"})).json()["family_id"]
        rid = (await c.post(f"{CP}/api/families/{fid}/persons", json={
            "name": "Проба", "is_care_recipient": True, "voice_uid": VUID, "language": "ru",
            "audio_password": PW})).json()["id"]
    print(f"FP={FP} VUID={VUID} rid={rid} PW={PW!r}", flush=True)

    # --- Session 1: authenticate by audio password + plant a fact -----------
    h1 = await session(FP, [f"Say in Russian, clearly: {PW}.",
                            "Say in Russian: Запиши пожалуйста, что я люблю ромашковый чай."])
    print("S1 heard:", h1, flush=True)
    await asyncio.sleep(14)   # extraction
    async with httpx.AsyncClient(timeout=15) as c:
        devs = (await c.get(f"{CP}/api/recipients/{rid}/devices")).json()["devices"]
        mem_v = await c.get(f"{CP}/{guid(VUID)}")
        mem_f = await c.get(f"{CP}/{guid(FP)}")
    bound = [d for d in devs if d["fingerprint"] == FP and d["status"] == "trusted"]
    H1 = bool(bound)
    # H3: extraction/session memory lands under the recipient voice_uid, while the
    # device fingerprint holds only the empty pre-grant start blob.
    v_q = json.loads(mem_v.json()["content"]).get("queue", []) if mem_v.status_code == 200 else []
    f_q = json.loads(mem_f.json()["content"]).get("queue", []) if mem_f.status_code == 200 else []
    H3 = len(v_q) >= 1 and len(f_q) == 0
    last_seen_1 = bound[0]["last_seen"] if bound else ""
    print(f"H1 device bound(trusted)={H1} devices={len(devs)}", flush=True)
    print(f"H3 memory-under-voice_uid queue={len(v_q)}, device-fp queue={len(f_q)} -> {H3}", flush=True)

    # --- Session 2: trusted device, NO password (P10) -----------------------
    await asyncio.sleep(1)
    h2 = await session(FP, ["Say in Russian: Привет! Расскажи что-нибудь хорошее, только коротко."])
    print("S2 heard:", h2, flush=True)
    async with httpx.AsyncClient(timeout=15) as c:
        devs2 = (await c.get(f"{CP}/api/recipients/{rid}/devices")).json()["devices"]
    last_seen_2 = next((d["last_seen"] for d in devs2 if d["fingerprint"] == FP), "")
    H2 = bool(last_seen_2) and last_seen_2 > last_seen_1   # trusted device re-resolved at start w/o password
    print(f"H2 P10 trusted-device re-resolve (last_seen advanced {last_seen_1} -> {last_seen_2}) = {H2}", flush=True)

    print(f"\n=== sub-4 voice-gate: H1={H1} H2={H2} H3={H3} ===", flush=True)

asyncio.run(main())
