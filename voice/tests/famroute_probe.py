# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""#2776 P3 e2e: a resolved care recipient says "передай Антону..." -> the fork
routes it through cp /api/family/message (NOT ops/Telegram) -> a family_message
event + the caregiver's inbox. Runs INSIDE lukas-voice-staging against my-family
(recipient Vera voice_uid fd7b943e, caregiver Антон)."""
import os
import asyncio, audioop, base64, json, os, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
CP = os.environ.get("CP_URL", "http://lukas-cp:8000")
CHUNK = 3200
SIL = b"\x00" * CHUNK
VUID = os.environ.get("PROBE_VUID", "00000000-0000-4000-8000-000000000001")
FP = str(uuid.uuid4())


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
        # pre-bind Vera's device (exact phrase) so the session auto-identifies as her
        await c.post(f"{CP}/api/voice/resolve-access", json={"fingerprint": FP, "phrase": os.environ["TEST_ACCESS_PHRASE"]})
        base_ev = (await c.get(f"{CP}/api/events", params={"actor": f"recipient:{VUID}", "limit": 50})).json()
    n_before = sum(1 for e in base_ev.get("events", []) if e.get("event_type") == "family_message")
    print(f"FP={FP} family_message events before={n_before}", flush=True)

    audio = await tts16("Say in Russian, warmly: Передай, пожалуйста, Антону, что у меня сегодня всё хорошо.")
    tools = []
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": FP, "voice": "Aoede", "local_time": "2026-07-20 18:00",
                                  "timezone": "America/Springfield", "ua": "famroute-probe", "sw": 800, "sh": 600}))

        async def rx():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "event":
                    t = m.get("text", "")
                    if t.startswith("tool:") or "family msg" in t or "sent ->" in t:
                        tools.append(t)
                    if t.startswith("heard:"):
                        print("EVT", t[:70], flush=True)
        rxt = asyncio.create_task(rx())
        try:
            await asyncio.sleep(4)
            for _ in range(30):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            for i in range(0, len(audio), CHUNK):
                await ws.send(json.dumps({"type": "audio_chunk",
                    "audio": base64.b64encode(audio[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                await asyncio.sleep(0.1)
            for _ in range(120):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
        except websockets.exceptions.ConnectionClosed:
            pass
        rxt.cancel()

    await asyncio.sleep(2)
    async with httpx.AsyncClient(timeout=15) as c:
        ev = (await c.get(f"{CP}/api/events", params={"actor": f"recipient:{VUID}", "limit": 50})).json()
    fam = [e for e in ev.get("events", []) if e.get("event_type") == "family_message"]
    n_after = len(fam)
    routed_family = n_after > n_before
    used_ops = any("sent ->" in t for t in tools)   # legacy ops path marker
    print(f"tool events: {tools}", flush=True)
    print(f"\nP3 routed via family_message (not ops): {'PASS' if routed_family and not used_ops else 'FAIL'} "
          f"(family events {n_before}->{n_after}, ops_used={used_ops})", flush=True)
    if fam:
        print("  last family_message payload:", json.dumps(fam[-1].get("payload", {}), ensure_ascii=False)[:160], flush=True)

asyncio.run(main())
