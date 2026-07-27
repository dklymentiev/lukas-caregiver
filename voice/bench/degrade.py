#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Degrade a clean stimulus line into the channel a cycle is meant to test.

Layer 2 of the determinism contract (lukas/bench/audio-methodology.md): pure DSP,
deterministic given (input file, parameter set, seed). The filtering and mixing are
done in numpy rather than shelled out, so a different ffmpeg build on the machine
cannot silently change the stimulus; the one exception is time-stretching, which
needs a phase vocoder, and there the ffmpeg version is recorded in the output.

Profiles (what each cycle is played through):
  clean     nothing but a level normalise
  home      real living-room ambient at a mild SNR (the default for standard cycles)
  tv        living-room ambient plus synthesised multi-voice babble
  phone     300-3400 Hz band + 8 kHz + G.711 mu-law round trip
  fast      time-compressed, pitch preserved
Profiles compose: the S4 telephone cycle is phone, S1 is tv, and so on.
"""
import glob
import hashlib
import io
import json
import os
import subprocess
import sys
import wave

import numpy as np
from scipy import signal

ROOT = os.path.dirname(os.path.abspath(__file__))
NOISE_DIR = os.path.join(ROOT, "noise")
OUT_RATE = 16000  # what the voice transport accepts: audio/pcm;rate=16000


def read_wav(path):
    with wave.open(path, "rb") as w:
        rate = w.getframerate()
        n = w.getnframes()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            pcm = pcm.reshape(-1, w.getnchannels()).mean(axis=1)
    return pcm, rate


def write_wav(path, x, rate):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    x = np.clip(x, -1.0, 1.0)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((x * 32767.0).astype(np.int16).tobytes())


def resample(x, src, dst):
    if src == dst:
        return x
    g = np.gcd(int(src), int(dst))
    return signal.resample_poly(x, dst // g, src // g)


def bandpass(x, rate, lo=300.0, hi=3400.0):
    hi = min(hi, rate / 2.0 - 100.0)
    sos = signal.butter(6, [lo / (rate / 2), hi / (rate / 2)], btype="band", output="sos")
    return signal.sosfilt(sos, x)


def mulaw_roundtrip(x, mu=255.0):
    """G.711 mu-law encode/decode. The quantisation IS the point: it is what a
    telephone line actually does to speech, and it is exactly reproducible."""
    s = np.sign(x)
    y = s * np.log1p(mu * np.abs(x)) / np.log1p(mu)
    q = np.round((y + 1.0) * 127.5)
    y = q / 127.5 - 1.0
    s = np.sign(y)
    return s * (np.expm1(np.abs(y) * np.log1p(mu))) / mu


def rms(x):
    return float(np.sqrt(np.mean(x ** 2) + 1e-12))


def mix_at_snr(sig, noise, snr_db, rng):
    """Mix noise under the signal at a stated SNR, measured on the speech-active part
    so that leading silence does not skew the level."""
    if len(noise) < len(sig):
        noise = np.tile(noise, int(np.ceil(len(sig) / len(noise))))
    start = rng.integers(0, max(1, len(noise) - len(sig)))
    noise = noise[start:start + len(sig)]
    active = sig[np.abs(sig) > (0.1 * np.max(np.abs(sig)) + 1e-9)]
    s_rms = rms(active if active.size else sig)
    n_rms = rms(noise)
    scale = s_rms / (n_rms * (10 ** (snr_db / 20.0)) + 1e-12)
    return sig + noise * scale


def load_noise(scene, rate, rng):
    files = sorted(glob.glob(os.path.join(NOISE_DIR, scene, "*.wav")))
    if not files:
        raise SystemExit("no noise wavs for scene %r under %s -- run the download first"
                         % (scene, NOISE_DIR))
    path = files[int(rng.integers(0, len(files)))]
    x, r = read_wav(path)
    return resample(x, r, rate), os.path.basename(path)


def babble(rate, seconds, rng):
    """TV-like babble built from our own rendered lines: several voices overlapped
    and pitch-shifted. It is NOT a real television, and the report says so; it is
    reproducible and carries no licensing question, which a YouTube rip would."""
    pool = sorted(glob.glob(os.path.join(ROOT, "audio", "v1", "*", "*.wav")))
    if not pool:
        return np.zeros(int(rate * seconds), dtype=np.float32)
    out = np.zeros(int(rate * seconds) + rate, dtype=np.float32)
    for k in range(4):
        p = pool[int(rng.integers(0, len(pool)))]
        x, r = read_wav(p)
        x = resample(x, r, rate)
        shift = 1.0 + 0.06 * (k - 1.5)          # detune each layer so it blurs
        x = resample(x, int(rate * shift), rate)
        reps = int(np.ceil(len(out) / max(len(x), 1)))
        x = np.tile(x, reps)[:len(out)]
        out += x * (0.7 ** k)
    return out[:int(rate * seconds)]


def atempo(x, rate, factor):
    """Time-compress without changing pitch. Needs a phase vocoder, so this is the
    one place ffmpeg is used; its version goes into the result for the record."""
    tmp_in, tmp_out = "/tmp/_at_in.wav", "/tmp/_at_out.wav"
    write_wav(tmp_in, x, rate)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", tmp_in,
                    "-filter:a", "atempo=%.3f" % factor, tmp_out], check=True)
    y, r = read_wav(tmp_out)
    for p in (tmp_in, tmp_out):
        try:
            os.remove(p)
        except OSError:
            pass
    return resample(y, r, rate)


def ffmpeg_version():
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout
        return out.splitlines()[0][:60]
    except Exception:
        return "unknown"


PROFILES = {
    "clean": {},
    "home": {"noise": "DLIVING", "snr_db": 20.0},
    "tv": {"noise": "DLIVING", "snr_db": 10.0, "babble": True},
    "phone": {"band": True, "rate": 8000, "mulaw": True},
    "fast": {"tempo": 1.45, "noise": "DLIVING", "snr_db": 22.0},
}


def degrade(path, profile, seed=0):
    cfg = PROFILES[profile]
    rng = np.random.default_rng(seed)
    x, rate = read_wav(path)
    used = {"profile": profile, "seed": seed}

    if cfg.get("tempo"):
        x = atempo(x, rate, cfg["tempo"])
        used["tempo"] = cfg["tempo"]
        used["ffmpeg"] = ffmpeg_version()

    work_rate = cfg.get("rate", rate)
    if work_rate != rate:
        x = resample(x, rate, work_rate)
    if cfg.get("band"):
        x = bandpass(x, work_rate)
        used["band"] = "300-3400"

    if cfg.get("noise"):
        n, fname = load_noise(cfg["noise"], work_rate, rng)
        if cfg.get("babble"):
            # Cut the ambient to the utterance length BEFORE adding babble: the DEMAND
            # recordings are minutes long and the babble is seconds, so mixing them raw
            # is a shape error waiting to happen.
            if len(n) < len(x):
                n = np.tile(n, int(np.ceil(len(x) / max(len(n), 1))))
            off = int(rng.integers(0, max(1, len(n) - len(x))))
            n = n[off:off + len(x)]
            b = babble(work_rate, len(x) / work_rate + 0.5, rng)[:len(n)]
            if len(b) < len(n):
                b = np.pad(b, (0, len(n) - len(b)))
            n = n + 0.9 * b
            used["babble"] = "synthesised from own TTS, 4 detuned layers"
        x = mix_at_snr(x, n, cfg["snr_db"], rng)
        used["noise"] = {"scene": cfg["noise"], "file": fname, "snr_db": cfg["snr_db"]}

    if cfg.get("mulaw"):
        x = mulaw_roundtrip(x)
        used["codec"] = "G.711 mu-law"

    x = resample(x, work_rate, OUT_RATE)
    peak = float(np.max(np.abs(x)) + 1e-9)
    x = x * (0.89 / peak)
    used["out_rate"] = OUT_RATE
    return x, used


def main():
    if len(sys.argv) < 3:
        sys.exit("usage: degrade.py <in.wav> <profile> [seed] [out.wav]")
    path, profile = sys.argv[1], sys.argv[2]
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    out = sys.argv[4] if len(sys.argv) > 4 else "/tmp/degraded.wav"
    x, used = degrade(path, profile, seed)
    write_wav(out, x, OUT_RATE)
    used["sha256"] = hashlib.sha256(io.open(out, "rb").read()).hexdigest()[:16]
    used["seconds"] = round(len(x) / OUT_RATE, 2)
    print(json.dumps(used, ensure_ascii=False))


if __name__ == "__main__":
    main()
