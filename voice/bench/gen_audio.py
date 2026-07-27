#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Render the TTS-voiced cycle lines once and FREEZE them.

The determinism rule from lukas/bench/audio-methodology.md: TTS output is not
bit-reproducible between calls, so rendering is a one-time act. A run of the
harness CONSUMES this frozen set; re-rendering is a deliberate version bump, never
a side effect. A line is re-rendered only when its own text changed, which is why
every cycle carries text_sha256 -- one edited line invalidates one file, not the set.

Usage:
  gen_audio.py                 render what is missing or stale
  gen_audio.py --force         re-render everything (bumps nothing; be deliberate)
  gen_audio.py --only N05,S2   render selected cycles
"""
import base64
import hashlib
import io
import json
import os
import sys
import time
import wave

import httpx

ROOT = os.path.dirname(os.path.abspath(__file__))
CYCLES = os.path.join(ROOT, "cycles.json")
SET_VERSION = os.environ.get("AUDIO_SET", "v1")
OUTDIR = os.path.join(ROOT, "audio", SET_VERSION)
MANIFEST = os.path.join(OUTDIR, "manifest.json")
MODEL = os.environ.get("TTS_MODEL", "gemini-3.1-flash-tts-preview")
RATE = 24000

# Two female voices, rotated. NOT four: the caller is the same elderly woman in
# every cycle, so mixing in male voices would change the persona and muddy the
# per-language WER comparison, which is the number these files exist to produce.
# V3/V4 exist as separate slots only so the uk and en cycles are visibly tagged.
VOICES = {"V1": "Kore", "V2": "Leda", "V3": "Kore", "V4": "Leda"}
CYCLE_VOICE = {"N28": "V3", "N29": "V4"}


def api_key():
    k = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if k:
        return k
    env = os.path.join(os.path.dirname(ROOT), ".env")
    if os.path.exists(env):
        for ln in io.open(env, encoding="utf-8"):
            if ln.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
                return ln.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("no GOOGLE_API_KEY in env or ../.env")


def voice_for(cycle_id, idx):
    if cycle_id in CYCLE_VOICE:
        return CYCLE_VOICE[cycle_id]
    return "V1" if idx % 2 == 0 else "V2"


def tts(key, text, voice_name):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (MODEL, key))
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {
                                     "prebuiltVoiceConfig": {"voiceName": voice_name}}}}}
    last = ""
    for attempt in range(3):
        try:
            with httpx.Client(timeout=90) as c:
                r = c.post(url, json=body)
            if r.status_code == 200:
                part = r.json()["candidates"][0]["content"]["parts"][0].get("inlineData", {})
                data = part.get("data", "")
                if data:
                    return base64.b64decode(data)
                last = "empty inlineData"
            else:
                last = "HTTP %s %s" % (r.status_code, r.text[:160])
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("TTS failed after 3 attempts: %s" % last)


def write_wav(path, pcm):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)


def main():
    force = "--force" in sys.argv
    only = set()
    for i, a in enumerate(sys.argv):
        if a == "--only" and i + 1 < len(sys.argv):
            only = {x.strip() for x in sys.argv[i + 1].split(",")}

    doc = json.load(io.open(CYCLES, encoding="utf-8"))
    old = {}
    if os.path.exists(MANIFEST):
        old = {e["key"]: e for e in json.load(io.open(MANIFEST, encoding="utf-8"))["files"]}

    key = api_key()
    files, rendered, reused, skipped_owner = [], 0, 0, 0

    for cyc in doc["cycles"]:
        if cyc["source"] != "tts":
            skipped_owner += 1
            continue
        if only and cyc["id"] not in only:
            for e in old.values():
                if e["cycle"] == cyc["id"]:
                    files.append(e)
                    reused += 1
            continue
        speech = [l for l in cyc["lines"] if l["type"] == "speech"]
        for idx, line in enumerate(speech):
            vslot = voice_for(cyc["id"], idx)
            k = "%s/%02d" % (cyc["id"], line["n"])
            rel = os.path.join(cyc["id"], "%02d.wav" % line["n"])
            path = os.path.join(OUTDIR, rel)
            prev = old.get(k)
            fresh = (prev and not force and os.path.exists(path)
                     and prev.get("text") == line["text"] and prev.get("voice") == vslot)
            if fresh:
                files.append(prev)
                reused += 1
                continue
            pcm = tts(key, line["text"], VOICES[vslot])
            write_wav(path, pcm)
            files.append({
                "key": k, "cycle": cyc["id"], "line": line["n"], "voice": vslot,
                "voice_name": VOICES[vslot], "text": line["text"],
                "path": rel, "bytes": len(pcm),
                "seconds": round(len(pcm) / 2.0 / RATE, 2),
                "sha256": hashlib.sha256(pcm).hexdigest(),
                "pause_after": line.get("pause_after", 0),
            })
            rendered += 1
            print("  rendered %s (%s, %.1fs)" % (k, VOICES[vslot], len(pcm) / 2.0 / RATE))

    # Carry forward the human-recorded entries. They are produced by split_owner.py
    # and cannot be regenerated; rebuilding the manifest from the TTS pass alone
    # quietly dropped them, leaving files on disk that the report no longer knew
    # were a human reading rather than a synthetic voice.
    files += [e for e in old.values() if e.get("source") == "owner"]
    files.sort(key=lambda e: e["key"])
    manifest = {
        "set": SET_VERSION,
        "model": MODEL,
        "rate": RATE,
        "note": ("FROZEN stimulus set. A harness run consumes these files; it never "
                 "re-renders them. Re-rendering changes the stimulus and makes runs "
                 "incomparable, so it is a deliberate version bump."),
        "voices": VOICES,
        "counts": {"files": len(files), "rendered_now": rendered, "reused": reused,
                   "owner_cycles_pending": skipped_owner},
        "total_seconds": round(sum(e["seconds"] for e in files), 1),
        "files": files,
    }
    os.makedirs(OUTDIR, exist_ok=True)
    io.open(MANIFEST, "w", encoding="utf-8").write(json.dumps(manifest, ensure_ascii=False, indent=1))
    print("set %s: %d files, %.1fs total (%d new, %d reused); %d owner cycles still pending audio"
          % (SET_VERSION, len(files), manifest["total_seconds"], rendered, reused, skipped_owner))


if __name__ == "__main__":
    main()
