#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Cut the owner's single recording into the individual cycle lines.

Boundaries come from silence detection, which is exact and repeatable. WHICH line
a segment is comes from transcribing it and matching against the script, because
counting segments would silently mis-assign everything after the first hesitation
-- and a mis-assigned line means a cycle is played the wrong stimulus and the whole
result is a lie that looks fine.

Alignment is monotonic: the reading follows the script in order, so a match may
never jump backwards. Segments that transcribe as a bare number are the spoken
markers and are dropped.
"""
import base64
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
import wave

import httpx

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(ROOT, "owner-raw", "owner-20260721.wav")
OUT = os.path.join(ROOT, "audio", os.environ.get("AUDIO_SET", "v1"))
MODEL = os.environ.get("ASR_MODEL", "gemini-3.1-flash-lite")
MIN_SEG = 0.45

ORD_STEMS = [
    ("одиннадцат", 11), ("двенадцат", 12), ("тринадцат", 13), ("четырнадцат", 14),
    ("пятнадцат", 15), ("шестнадцат", 16), ("семнадцат", 17), ("восемнадцат", 18),
    ("девятнадцат", 19), ("двадцат", 20), ("десят", 10), ("перв", 1), ("втор", 2),
    ("трет", 3), ("четверт", 4), ("пят", 5), ("шест", 6), ("седьм", 7), ("восьм", 8),
    ("девят", 9),
]


def ordinal_of(word):
    for stem, val in ORD_STEMS:
        if word.startswith(stem):
            return val
    if word.isdigit():
        return int(word)
    return None


def leading_marker(text):
    """The spoken line number at the start of a segment, and how many words it took.

    Alignment runs on THESE, not on how well a segment matches its script line. The
    first version matched by content and lost exactly the line that is meant to be
    unintelligible -- the indistinct take, the most valuable one in the set. The
    numbers are why they were dictated in the first place."""
    w = norm(text)
    if not w:
        return None, 0
    first = ordinal_of(w[0])
    if first is None:
        return None, 0
    if first == 20 and len(w) > 1:
        second = ordinal_of(w[1])
        if second and second < 10:
            return 20 + second, 2
    return first, 1


def key():
    for ln in io.open(os.path.join(os.path.dirname(ROOT), ".env"), encoding="utf-8"):
        if ln.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
            return ln.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("no key")


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower().replace("ё", "е")
    return [w for w in re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE).split() if w]


def overlap(a, b):
    A, B = set(norm(a)), set(norm(b))
    if not A or not B:
        return 0.0
    return len(A & B) / max(len(A), len(B))


def segments():
    p = subprocess.run(["ffmpeg", "-i", RAW, "-af", "silencedetect=noise=-32dB:d=0.6",
                        "-f", "null", "-"], capture_output=True, text=True)
    starts, ends = [], []
    for m in re.finditer(r"silence_start:\s*([\d.]+)", p.stderr):
        starts.append(float(m.group(1)))
    for m in re.finditer(r"silence_end:\s*([\d.]+)", p.stderr):
        ends.append(float(m.group(1)))
    with wave.open(RAW, "rb") as w:
        total = w.getnframes() / w.getframerate()
    marks = [0.0] + ends
    stops = starts + [total]
    segs = []
    for a, b in zip(marks, stops):
        if b - a >= MIN_SEG:
            segs.append((round(a, 3), round(b, 3)))
    return segs


def subsegments(a, b, min_gap=0.20):
    """Pauses inside one segment, used when the spoken number ran straight into the
    line and both landed in the same piece."""
    p = subprocess.run(["ffmpeg", "-i", RAW, "-ss", str(a), "-to", str(b),
                        "-af", "silencedetect=noise=-32dB:d=%s" % min_gap, "-f", "null", "-"],
                       capture_output=True, text=True)
    starts = [float(m.group(1)) for m in re.finditer(r"silence_start:\s*([\d.]+)", p.stderr)]
    ends = [float(m.group(1)) for m in re.finditer(r"silence_end:\s*([\d.]+)", p.stderr)]
    marks = [0.0] + ends
    stops = starts + [b - a]
    return [(a + s, a + e) for s, e in zip(marks, stops) if e - s >= 0.25]


def cut(a, b, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", RAW,
                    "-ss", str(max(0.0, a - 0.15)), "-to", str(b + 0.25),
                    "-ac", "1", "-ar", "16000", dst], check=True)


def transcribe(k, path):
    # Too short to contain a word: the API rejects it with a bare INVALID_ARGUMENT,
    # which says nothing about the real cause (a sliver of a sub-segment).
    with wave.open(path, "rb") as w:
        if w.getnframes() / w.getframerate() < 0.25:
            return ""
    data = base64.b64encode(io.open(path, "rb").read()).decode()
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (MODEL, k))
    body = {"contents": [{"parts": [
        {"text": "Transcribe this Russian speech verbatim. Return only the words, no commentary."},
        {"inlineData": {"mimeType": "audio/wav", "data": data}}]}],
        "generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}}
    # No silent failure here. The first attempt used a model name that does not
    # exist; every segment came back empty, nothing matched, and the output looked
    # like a bad recording rather than a bad request. An error must be loud enough
    # to stop the run.
    with httpx.Client(timeout=90) as c:
        r = c.post(url, json=body)
    if r.status_code != 200:
        raise RuntimeError("ASR HTTP %s: %s" % (r.status_code, r.text[:200]))
    try:
        return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return ""  # a genuinely silent segment


def main():
    doc = json.load(io.open(os.path.join(ROOT, "cycles.json"), encoding="utf-8"))
    expected = []
    for c in doc["cycles"]:
        if c["source"] != "owner":
            continue
        for l in c["lines"]:
            if l["type"] == "speech":
                expected.append({"cycle": c["id"], "n": l["n"], "text": l["text"]})
    expected.sort(key=lambda e: e["n"])

    k = key()
    segs = segments()
    print("%d segments, %d lines expected" % (len(segs), len(expected)))

    tmp = "/tmp/_seg.wav"
    heard = []
    for i, (a, b) in enumerate(segs):
        cut(a, b, tmp)
        txt = transcribe(k, tmp)
        heard.append({"i": i, "a": a, "b": b, "text": txt})
        print("  %2d  %6.2f-%6.2f  %s" % (i, a, b, txt[:70]), flush=True)

    # Marker-driven alignment. Line N is everything spoken between marker N and the
    # next marker. Content similarity is kept only as a REPORTED confidence, never as
    # the mechanism, so a line that transcribes badly still lands where it belongs.
    marks = []
    for j, h in enumerate(heard):
        num, words_used = leading_marker(h["text"])
        if num is None:
            continue
        rest = " ".join(norm(h["text"])[words_used:])
        marks.append({"seg": j, "num": num, "rest": rest})

    # Explicit boundaries for lines the automatic pass cannot place. WHY a file and
    # not more heuristics: an earlier repair pass that hunted for markers inside
    # segments fixed one line and shuffled two others. Boundaries are data; stating
    # three of them by hand is honest and reproducible, guessing at them is not.
    OV = os.path.join(ROOT, "owner-raw", "overrides.json")
    overrides = json.load(io.open(OV, encoding="utf-8")) if os.path.exists(OV) else {}

    by_num = {}
    for idx, m in enumerate(marks):
        nxt = marks[idx + 1]["seg"] if idx + 1 < len(marks) else len(heard)
        # If the number and the line were spoken without a pause, the content starts
        # inside the marker segment; find the pause within it and skip the number.
        start_seg, start_at = m["seg"] + 1, None
        if m["rest"]:
            sub = subsegments(heard[m["seg"]]["a"], heard[m["seg"]]["b"])
            if len(sub) >= 2 and (heard[m["seg"]]["b"] - sub[1][0]) >= 0.6:
                # Only trust an in-segment split if what remains is long enough to be
                # a line. Without this guard one cut came out 0.11 seconds long and
                # would have been played into the service as if it were a sentence.
                start_seg, start_at = m["seg"], sub[1][0]
        segs_for = list(range(start_seg, nxt))
        if segs_for:
            by_num[m["num"]] = {"segs": segs_for, "start_at": start_at, "rest": m["rest"]}

    assigned = []
    for e in expected:
        got = by_num.get(e["n"])
        if not got and str(e["n"]) in (json.load(io.open(os.path.join(ROOT, 'owner-raw', 'overrides.json'), encoding='utf-8')) if os.path.exists(os.path.join(ROOT, 'owner-raw', 'overrides.json')) else {}):
            assigned.append({**e, "seg": -1, "segs": [], "start_at": None, "score": 0.0, "heard": "(placed by override)"})
            continue
        if not got:
            assigned.append({**e, "seg": None, "score": 0.0, "heard": ""})
            continue
        text = " ".join(heard[j]["text"] for j in got["segs"]).strip()
        if got["rest"]:
            text = (got["rest"] + " " + text).strip()
        assigned.append({**e, "seg": got["segs"][0], "segs": got["segs"],
                         "start_at": got["start_at"],
                         "score": round(overlap(e["text"], text), 2), "heard": text})

    ok = 0
    bad = []
    manifest_add = []
    for m in assigned:
        if m["seg"] is None:
            print("UNMATCHED  line %2d  %s" % (m["n"], m["text"][:60]))
            continue
        ov = overrides.get(str(m["n"]))
        if ov:
            a, b = float(ov[0]), float(ov[1])
        else:
            segs = m.get("segs") or [m["seg"]]
            a = m.get("start_at") or heard[segs[0]]["a"]
            b = heard[segs[-1]]["b"]
        dst = os.path.join(OUT, m["cycle"], "%02d.wav" % m["n"])
        cut(a, b, dst)
        with wave.open(dst, "rb") as w:
            secs = round(w.getnframes() / w.getframerate(), 2)
        manifest_add.append({"key": "%s/%02d" % (m["cycle"], m["n"]), "cycle": m["cycle"],
                             "line": m["n"], "voice": "OWNER", "voice_name": "owner recording",
                             "text": m["text"], "path": os.path.relpath(dst, OUT),
                             "seconds": secs, "source": "owner",
                             "match_score": m["score"], "heard": m["heard"]})
        # Verify the FILE, not the plan. Re-transcribe what was actually written and
        # compare with the script: a cut that swallowed the next line or lost half of
        # its own reads fine in the alignment log and is wrong on disk.
        check = transcribe(k, dst)
        conf = overlap(m["text"], check)
        verdict = "ok   " if conf >= 0.6 else "CHECK"
        if conf < 0.6:
            bad.append((m["n"], m["cycle"], round(conf, 2), secs, check[:60]))
        ok += 1
        manifest_add[-1]["verify_score"] = round(conf, 2)
        manifest_add[-1]["verify_heard"] = check
        print("%s %-4s line %2d  conf %.2f  %5.2fs  %s" % (verdict, m["cycle"], m["n"], conf, secs,
                                                           check[:52]))

    io.open(os.path.join(ROOT, "owner-raw", "alignment.json"), "w", encoding="utf-8").write(
        json.dumps({"segments": heard, "assigned": assigned}, ensure_ascii=False, indent=1))

    mpath = os.path.join(OUT, "manifest.json")
    man = json.load(io.open(mpath, encoding="utf-8"))
    man["files"] = [f for f in man["files"] if f.get("source") != "owner"] + manifest_add
    man["files"].sort(key=lambda e: e["key"])
    man["counts"]["files"] = len(man["files"])
    man["counts"]["owner_files"] = len(manifest_add)
    io.open(mpath, "w", encoding="utf-8").write(json.dumps(man, ensure_ascii=False, indent=1))
    print("\nplaced %d/%d owner lines" % (ok, len(expected)))


if __name__ == "__main__":
    main()
