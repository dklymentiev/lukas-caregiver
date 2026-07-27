# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Barge-in probe (Etap 0 A7 / #2762): speaks to /ws with TTS audio, interrupts
the agent mid-monologue, measures (a) interrupt relay latency, (b) audio_response
chunks still arriving AFTER the interrupt relay (the tail fix #1 targets), and
(c) that the agent resumes speaking after the interruption (no over-suppression).
Runs INSIDE the container."""
import os
import asyncio, audioop, base64, json, os, time, uuid
import httpx, websockets

KEY = os.environ["GOOGLE_API_KEY"]
TTS_MODEL = "gemini-3.1-flash-tts-preview"


async def tts_pcm16k(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{TTS_MODEL}:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}}
    for _ in range(3):
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(url, json=body)
        try:
            pcm24 = base64.b64decode(r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
            return audioop.ratecv(pcm24, 2, 1, 24000, 16000, None)[0]
        except (KeyError, IndexError):
            await asyncio.sleep(1.5)
    raise RuntimeError("TTS failed")


CHUNK = 3200
SIL = b"\x00" * CHUNK


async def main():
    t0 = time.monotonic()
    say = lambda *a: print(f"[{time.monotonic()-t0:6.2f}]", *a, flush=True)
    q = await tts_pcm16k("Say in Russian: Расскажи мне пожалуйста длинную подробную историю про город Спрингфилд, минуты на две.")
    intr = await tts_pcm16k("Say in Russian, urgently: Стоп! Стоп, подожди, хватит, помолчи!")
    st = {"audio_n": 0, "interrupt_at": None, "intr_started": None,
          "audio_after_relay": 0, "audio_resumed_after_relay": 0, "first_audio_at": None, "last_audio_at": None}
    interrupt_now = asyncio.Event()

    _fp = str(uuid.uuid4())
    async with httpx.AsyncClient(timeout=15) as _c:
        await _c.post(os.environ.get("CP_URL", "http://lukas-cp:8000") + "/api/voice/resolve-access", json={"fingerprint": _fp, "phrase": os.environ["TEST_ACCESS_PHRASE"]})
    async with websockets.connect("ws://localhost:8001/ws", max_size=2**23) as ws:
        await ws.send(json.dumps({"uid": _fp, "voice": "Aoede", "local_time": "2026-07-20 16:00",
                                  "timezone": "America/Springfield", "ua": "barge-probe", "sw": 800, "sh": 600}))

        async def mic():
            async def stream(pcm):
                for i in range(0, len(pcm), CHUNK):
                    await ws.send(json.dumps({"type": "audio_chunk",
                        "audio": base64.b64encode(pcm[i:i+CHUNK].ljust(CHUNK, b"\x00")).decode()}))
                    await asyncio.sleep(0.1)
            await asyncio.sleep(2)
            say("MIC: question ->"); await stream(q)
            while not interrupt_now.is_set():
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)
            st["intr_started"] = time.monotonic() - t0
            say("MIC: INTERRUPTION ->"); await stream(intr)
            for _ in range(120):
                await ws.send(json.dumps({"type": "audio_chunk", "audio": base64.b64encode(SIL).decode()}))
                await asyncio.sleep(0.1)

        async def rx():
            async for raw in ws:
                m = json.loads(raw); ty = m.get("type"); now = time.monotonic() - t0
                if ty == "audio_response":
                    st["audio_n"] += 1; st["last_audio_at"] = now
                    if st["first_audio_at"] is None:
                        st["first_audio_at"] = now; say("RX: first audio_response")
                    if st["interrupt_at"]:
                        dt = now - st["interrupt_at"]
                        if 0.5 < dt <= 2.0:
                            st["audio_after_relay"] += 1        # the tail we want gone
                        elif dt > 3.0:
                            st["audio_resumed_after_relay"] += 1  # the NEW answer (should exist)
                    if st["audio_n"] == 12 and not interrupt_now.is_set():
                        say("RX: agent mid-speech -> interrupt"); interrupt_now.set()
                elif ty == "interrupt":
                    st["interrupt_at"] = now; say("RX: INTERRUPT relay received")
                elif ty in ("error", "end_call"):
                    say(f"RX: {ty}: {str(m)[:80]}")

        mic_t = asyncio.create_task(mic())
        try:
            await asyncio.wait_for(rx(), timeout=90)
        except asyncio.TimeoutError:
            pass
        mic_t.cancel()

    say("=== VERDICT ===")
    ok = True
    if st["interrupt_at"] and st["intr_started"]:
        lat = st["interrupt_at"] - st["intr_started"]
        say(f"O2a interrupt relay latency: {lat:.2f}s " + ("PASS" if lat < 3 else "FAIL")); ok &= lat < 3
    else:
        say(f"O2a interrupt relay NOT RECEIVED (intr_started={st['intr_started']}) FAIL"); ok = False
    say(f"O2b audio tail after relay (0.5-2s): {st['audio_after_relay']} " + ("PASS" if st['audio_after_relay'] < 3 else "FAIL")); ok &= st['audio_after_relay'] < 3
    say(f"O3 agent resumed after interrupt (>3s): {st['audio_resumed_after_relay']} " + ("PASS" if st['audio_resumed_after_relay'] > 0 else "FAIL")); ok &= st['audio_resumed_after_relay'] > 0
    say(f"total audio chunks={st['audio_n']}, first at {st['first_audio_at']}")
    say("RESULT: " + ("PASS" if ok else "FAIL"))

asyncio.run(main())
