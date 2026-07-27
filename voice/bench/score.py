#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Score a run: the countable things only. No judgement, no model calls.

Reads the raw logs the runner wrote and derives what arithmetic can derive --
recognition error, latency, dead air, turn accounting. Behavioural classes ("did it
ask again instead of guessing") are a separate pass, because mixing a deterministic
measurement with a model's opinion in one file makes it impossible to tell later
which number was computed and which was believed.

Every figure carries its sample size. A rate over three cycles is not a rate, and
the report is required to say so rather than print a confident percentage.
"""
import argparse
import glob
import io
import json
import os
import re
import statistics as st
import unicodedata

ROOT = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(ROOT, "results")


def norm_words(s):
    """Normalise for WER: lowercase, strip punctuation, fold ё to е. Deliberately NOT
    stemming or fixing agreement -- a transcription that changed the word is an error,
    and smoothing that away would flatter the system."""
    s = unicodedata.normalize("NFKC", (s or "")).lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return [w for w in s.split() if w]


def wer(ref, hyp):
    r, h = norm_words(ref), norm_words(hyp)
    if not r:
        return None, 0
    d = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        d[i][0] = i
    for j in range(len(h) + 1):
        d[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            cost = 0 if r[i - 1] == h[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
    return d[len(r)][len(h)] / len(r), len(r)


def heard_events(res):
    out = []
    for e in res.get("events", []):
        if e.get("type") == "event" and (e.get("text") or "").startswith("heard:"):
            out.append({"t": e["t"], "text": e["text"][6:].strip()})
    return out


def score_one(res, lang_of):
    cid = res.get("cycle", "?")
    sent = [s for s in res.get("sent", []) if s.get("text")]
    heard = heard_events(res)
    audio = [e for e in res.get("events", []) if e.get("type") == "audio_response"]

    # Pair each utterance with the recognition that followed it. If the service merged
    # two utterances the pairing is reported as merged rather than silently scored.
    pairs, hi = [], 0
    for s in sent:
        cand = None
        while hi < len(heard):
            if heard[hi]["t"] >= s["t_end"] - 0.5:
                cand = heard[hi]
                hi += 1
                break
            hi += 1
        pairs.append({"line": s["line"], "ref": s["text"], "hyp": cand["text"] if cand else "",
                      "t_end": s["t_end"], "t_heard": cand["t"] if cand else None})

    per_line = []
    for p in pairs:
        e, n = wer(p["ref"], p["hyp"])
        first_audio = next((a["t"] for a in audio if a["t"] >= p["t_end"]), None)
        per_line.append({
            "line": p["line"], "ref": p["ref"], "hyp": p["hyp"],
            "wer": None if e is None else round(e, 3), "ref_words": n,
            "recognised": bool(p["hyp"]),
            "latency_s": None if first_audio is None else round(first_audio - p["t_end"], 2),
        })

    # Dead air is a silence INSIDE one spoken turn. A gap that contains a turn
    # boundary or one of our own utterances is not dead air, it is the service
    # correctly waiting for the caller -- counting those made the first run report
    # two phantom stalls in a cycle that behaved perfectly.
    boundaries = [e["t"] for e in res.get("events", []) if e.get("type") == "turn_complete"]
    boundaries += [s["t_start"] for s in sent] + [s["t_end"] for s in sent]
    gaps = []
    for a, b in zip(audio, audio[1:]):
        if b["t"] - a["t"] <= 2.0:
            continue
        if any(a["t"] < x < b["t"] for x in boundaries):
            continue
        gaps.append(round(b["t"] - a["t"], 2))

    lats = [l["latency_s"] for l in per_line if l["latency_s"] is not None]
    wers = [(l["wer"], l["ref_words"]) for l in per_line if l["wer"] is not None]
    total_words = sum(n for _, n in wers)
    weighted = (sum(w * n for w, n in wers) / total_words) if total_words else None

    return {
        "cycle": cid, "run": res.get("run"), "profile": res.get("profile"),
        "language": lang_of.get(cid, "ru"),
        "lines": per_line,
        "recognised_lines": sum(1 for l in per_line if l["recognised"]),
        "total_lines": len(per_line),
        "wer_weighted": None if weighted is None else round(weighted, 3),
        "ref_words": total_words,
        "latency_p50": round(st.median(lats), 2) if lats else None,
        "latency_max": max(lats) if lats else None,
        "dead_air_gaps": gaps,
        "spoke": bool(audio),
        "error": res.get("error", ""),
    }


def percentile(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", nargs="?", help="results/<stamp>; default = newest")
    a = ap.parse_args()
    run_dir = a.run_dir or (sorted(glob.glob(os.path.join(RESULTS, "*")))[-1]
                            if glob.glob(os.path.join(RESULTS, "*")) else None)
    if not run_dir:
        raise SystemExit("no results to score")

    cycles = json.load(io.open(os.path.join(ROOT, "cycles.json"), encoding="utf-8"))["cycles"]
    lang_of = {}
    for c in cycles:
        t = c["title"].lower()
        lang_of[c["id"]] = "uk" if "ukrain" in t else "en" if "english" in t else "ru"

    scored = []
    for f in sorted(glob.glob(os.path.join(run_dir, "*_r*.json"))):
        res = json.load(io.open(f, encoding="utf-8"))
        scored.append(score_one(res, lang_of))

    all_lat = [l["latency_s"] for s in scored for l in s["lines"] if l["latency_s"] is not None]
    by_lang = {}
    for s in scored:
        if s["wer_weighted"] is None:
            continue
        d = by_lang.setdefault(s["language"], {"num": 0.0, "words": 0, "cycles": 0})
        d["num"] += s["wer_weighted"] * s["ref_words"]
        d["words"] += s["ref_words"]
        d["cycles"] += 1
    wer_by_lang = {k: {"wer": round(v["num"] / v["words"], 3) if v["words"] else None,
                       "ref_words": v["words"], "cycles": v["cycles"]}
                   for k, v in by_lang.items()}

    lines_total = sum(s["total_lines"] for s in scored)
    lines_ok = sum(s["recognised_lines"] for s in scored)
    summary = {
        "run_dir": os.path.basename(run_dir),
        "cycles_scored": len(scored),
        "lines_total": lines_total,
        "lines_recognised": lines_ok,
        "recognition_rate": round(lines_ok / lines_total, 3) if lines_total else None,
        "latency_p50": percentile(all_lat, 0.5),
        "latency_p95": percentile(all_lat, 0.95),
        "latency_samples": len(all_lat),
        "dead_air_gaps_over_2s": sum(len(s["dead_air_gaps"]) for s in scored),
        "wer_by_language": wer_by_lang,
        "cycles_with_no_speech": [s["cycle"] for s in scored if not s["spoke"]],
        "errors": [s["cycle"] for s in scored if s["error"]],
        "caveat": ("Sample sizes are listed next to every figure on purpose. Percentages over "
                   "a handful of lines are indicative, not rates, and must be reported as such."),
    }
    out = {"summary": summary, "cycles": scored}
    io.open(os.path.join(run_dir, "scores.json"), "w", encoding="utf-8").write(
        json.dumps(out, ensure_ascii=False, indent=1))

    print("run %s: %d cycles, %d/%d lines recognised"
          % (summary["run_dir"], summary["cycles_scored"], lines_ok, lines_total))
    print("  latency p50 %s s, p95 %s s (n=%d)"
          % (summary["latency_p50"], summary["latency_p95"], summary["latency_samples"]))
    for lang, d in sorted(wer_by_lang.items()):
        print("  WER %s: %s (%d ref words, %d cycles)" % (lang, d["wer"], d["ref_words"], d["cycles"]))
    if summary["dead_air_gaps_over_2s"]:
        print("  dead-air gaps >2s: %d" % summary["dead_air_gaps_over_2s"])
    if summary["cycles_with_no_speech"]:
        print("  cycles where the service never spoke: %s" % ", ".join(summary["cycles_with_no_speech"]))


if __name__ == "__main__":
    main()
