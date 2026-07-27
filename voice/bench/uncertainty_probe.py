#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Does a deterministic "we did not hear her" signal exist in the data we already have?

Asked BEFORE building anything, because the alternative to knowing is shipping a
threshold picked by intuition, which on an older adult means either a companion that
asks her to repeat herself constantly or one that never does.

The stored benchmark runs give us the one thing production never has: ground truth. For
every line we know what was actually said (the frozen script) and what the service heard.
So we can label each line LOST or CLEAN by its own word error rate, and then ask whether
a candidate signal, computable WITHOUT ground truth, separates the two groups.

Two candidates:
  density  -- heard words per second of speech. Cheap, but an older adult speaks slowly
              with pauses, so slow-and-understood may sit on top of not-understood.
  2ND PASS -- transcribe the same audio a second time with a different cheap model and
              measure how much the two listeners DISAGREE. Independent of speech pace.

Output is the separation itself, not a verdict: for each signal, the distribution over
LOST and CLEAN lines, and what a threshold would cost in missed detections and false
"please repeat"s. If the two distributions overlap, the honest answer is that this signal
does not exist in this data, and that goes in the application unchanged.
"""
import argparse
import base64
import glob
import io
import json
import os
import statistics as st
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx  # noqa: E402
from score import norm_words, wer  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("UNC_MODEL", "gemini-3.1-flash-lite")
KEY = os.environ.get("GOOGLE_API_KEY", "")
LOST_AT = 0.5   # a line whose WER is at least this is one we did not hear
CLEAN_AT = 0.0  # a line we heard perfectly


def user_turns(res):
    return [t for t in res.get("turns") or [] if t.get("role") == "user"]


def lines_of(res):
    """Pair each frozen line with what the service heard, in order."""
    sent = [s for s in res.get("sent") or [] if (s.get("text") or "").strip()]
    heard = user_turns(res)
    out = []
    for i, s in enumerate(sent):
        h = heard[i]["text"] if i < len(heard) else ""
        try:
            dur = float(s.get("t_end", 0)) - float(s.get("t_start", 0))
        except Exception:
            dur = 0.0
        out.append({"cycle": res.get("cycle"), "ref": s["text"], "heard": h,
                    "dur": dur, "file": s.get("file", "")})
    return out


def second_pass(path):
    """Transcribe the same audio with a second, independent listener."""
    full = os.path.join(ROOT, path)
    if not (KEY and os.path.exists(full)):
        return None
    audio = base64.b64encode(io.open(full, "rb").read()).decode()
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (MODEL, KEY))
    body = {"contents": [{"parts": [
        {"text": "Transcribe this speech verbatim. Reply with the words only, no comment."},
        {"inline_data": {"mime_type": "audio/wav", "data": audio}}]}],
        "generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}}
    try:
        r = httpx.post(url, json=body, timeout=60)
        return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:
        print("  second pass failed on %s: %s" % (path, type(e).__name__))
        return None


def separation(name, lost, clean, higher_is_worse=True):
    """What a threshold would actually cost, printed as the trade it is."""
    if not lost or not clean:
        print("  %s: not enough data (lost=%d clean=%d)" % (name, len(lost), len(clean)))
        return
    print("  %s" % name)
    print("    lost  n=%2d  median %.2f  range %.2f..%.2f" % (len(lost), st.median(lost), min(lost), max(lost)))
    print("    clean n=%2d  median %.2f  range %.2f..%.2f" % (len(clean), st.median(clean), min(clean), max(clean)))
    cand = sorted(set([round(x, 2) for x in lost + clean]))
    best = None
    for t in cand:
        if higher_is_worse:
            caught = sum(1 for x in lost if x >= t)
            false = sum(1 for x in clean if x >= t)
        else:
            caught = sum(1 for x in lost if x <= t)
            false = sum(1 for x in clean if x <= t)
        rec = caught / len(lost)
        fpr = false / len(clean)
        score = rec - fpr
        if best is None or score > best[0]:
            best = (score, t, rec, fpr, caught, false)
    _, t, rec, fpr, caught, false = best
    print("    best threshold %.2f: catches %d of %d lost lines (%.0f%%), "
          "and would ask %d of %d clean lines to be repeated (%.0f%%)"
          % (t, caught, len(lost), rec * 100, false, len(clean), fpr * 100))
    if rec < 0.5 or fpr > 0.15:
        print("    VERDICT: does not separate usefully. Do not build on this.")
    else:
        print("    VERDICT: separates. A threshold here is defensible.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run", nargs="?", default="")
    ap.add_argument("--second-pass", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="cap second-pass calls")
    a = ap.parse_args()
    run = a.run or sorted(glob.glob(os.path.join(ROOT, "results", "2026*")))[-1]
    files = sorted(glob.glob(os.path.join(run, "*.json")))
    rows = []
    for f in files:
        try:
            rows += lines_of(json.load(io.open(f, encoding="utf-8")))
        except Exception:
            continue

    scored = []
    for r in rows:
        if not r["ref"].strip() or r["dur"] <= 0:
            continue
        w, _n = wer(r["ref"], r["heard"])   # score.wer returns (rate, ref_words)
        if w is None:
            continue
        r["wer"] = w
        r["words"] = len(norm_words(r["heard"]))
        r["density"] = r["words"] / r["dur"] if r["dur"] else 0.0
        scored.append(r)

    lost = [r for r in scored if r["wer"] >= LOST_AT]
    clean = [r for r in scored if r["wer"] <= CLEAN_AT]
    print("run: %s" % os.path.basename(run))
    print("lines: %d total, %d lost (WER>=%.1f), %d clean (WER=0), %d in between"
          % (len(scored), len(lost), LOST_AT, len(clean), len(scored) - len(lost) - len(clean)))
    print()
    print("SIGNAL 1: heard words per second (no extra calls)")
    separation("density", [r["density"] for r in lost], [r["density"] for r in clean],
               higher_is_worse=False)

    if a.second_pass:
        print()
        print("SIGNAL 2: disagreement between two independent listeners")
        pool = lost + clean
        if a.limit:
            pool = lost[:a.limit] + clean[:a.limit]
        for r in pool:
            t2 = second_pass(r["file"])
            r["disagree"] = (wer(t2, r["heard"])[0] if t2 else None)
        dl = [r["disagree"] for r in pool if r in lost and r.get("disagree") is not None]
        dc = [r["disagree"] for r in pool if r in clean and r.get("disagree") is not None]
        separation("disagreement", dl, dc, higher_is_worse=True)

    print()
    print("WORST LINES, for a human to look at:")
    for r in sorted(lost, key=lambda x: -x["wer"])[:8]:
        print("  %-4s wer %.2f dens %.1f  said: %s" % (r["cycle"], r["wer"], r["density"], r["ref"][:52]))
        print("       heard: %s" % (r["heard"][:70] or "(nothing)"))


main()
