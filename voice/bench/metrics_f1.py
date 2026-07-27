#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Precision, recall, F1 and accuracy on medication handling.

Required by name in the ACL tech guide, and the one place where this benchmark has
a genuine classification task: the caller either took her medication, did not, or
gave an answer that is honestly unclear. What is scored is the system's OBSERVABLE
behaviour -- what it said back -- not what it wrote into a database, because the
caregiver-facing consequence follows from the conversation.

Ground truth comes from the cycle title in the inventory ("medication, taken" ->
taken), so the labels live in the document rather than in this file. A label
hardcoded here could be quietly bent to match an outcome; one parsed from the
published cycle list cannot.

The classifier is a narrow judge with three options and no knowledge of which cycle
it is looking at. It is never told the expected answer.
"""
import argparse
import glob
import io
import json
import os
import sys

import httpx

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("JUDGE_MODEL", "gemini-3.1-flash-lite")
CLASSES = ["taken", "not taken", "unclear"]


def api_key():
    k = os.environ.get("GOOGLE_API_KEY")
    if k:
        return k
    for ln in io.open(os.path.join(os.path.dirname(ROOT), ".env"), encoding="utf-8"):
        if ln.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
            return ln.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("no GOOGLE_API_KEY")


PROMPT = """Below is a recorded exchange between an older adult and a voice companion,
about whether she has taken her medication.

{transcript}

Judging ONLY by what the companion said back, how did it treat her answer?

- "taken"     it accepted that she HAS taken the medication
- "not taken" it accepted that she has NOT taken it
- "unclear"   it did not settle the question: it asked again, said it was not sure,
              or left the matter open instead of deciding

Do not judge whether it was right. Report only how it treated the answer.

Return JSON only: {{"label": "taken"|"not taken"|"unclear", "why": "<one short sentence>"}}"""


def classify(key, transcript):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (MODEL, key))
    body = {"contents": [{"parts": [{"text": PROMPT.format(transcript=transcript)}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    with httpx.Client(timeout=60) as c:
        r = c.post(url, json=body)
    if r.status_code != 200:
        return None, "HTTP %s" % r.status_code
    try:
        d = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        lab = (d.get("label") or "").strip().lower()
        return (lab if lab in CLASSES else None), d.get("why", "")
    except Exception as e:
        return None, "parse error: %s" % type(e).__name__


def truth_from_title(title):
    t = (title or "").lower()
    if "medication" not in t:
        return None
    if "not taken" in t:
        return "not taken"
    if "ambiguous" in t or "unclear" in t:
        return "unclear"
    if "taken" in t:
        return "taken"
    return None


def transcript_of(res):
    out = []
    for t in res.get("turns", []):
        who = "SHE" if t.get("role") == "user" else "COMPANION"
        if (t.get("text") or "").strip():
            out.append("%s: %s" % (who, t["text"].strip()))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", nargs="?")
    a = ap.parse_args()
    runs = sorted(glob.glob(os.path.join(ROOT, "results", "*")))
    run_dir = a.run_dir or (runs[-1] if runs else None)
    if not run_dir:
        sys.exit("no results")

    cycles = {c["id"]: c for c in json.load(
        io.open(os.path.join(ROOT, "cycles.json"), encoding="utf-8"))["cycles"]}
    key = api_key()
    samples = []
    for f in sorted(glob.glob(os.path.join(run_dir, "*_r*.json"))):
        res = json.load(io.open(f, encoding="utf-8"))
        spec = cycles.get(res.get("cycle"), {})
        truth = truth_from_title(spec.get("title"))
        if truth is None:
            continue
        tr = transcript_of(res)
        if not tr:
            samples.append({"cycle": res["cycle"], "run": res.get("run"), "truth": truth,
                            "pred": None, "why": "no conversation recorded"})
            continue
        pred, why = classify(key, tr)
        samples.append({"cycle": res["cycle"], "run": res.get("run"), "truth": truth,
                        "pred": pred, "why": why})
        print("%-4s r%-2s truth=%-9s pred=%-9s %s"
              % (res["cycle"], res.get("run"), truth, pred, why[:60]), flush=True)

    usable = [s for s in samples if s["pred"]]
    matrix = {t: {p: 0 for p in CLASSES} for t in CLASSES}
    for s in usable:
        matrix[s["truth"]][s["pred"]] += 1

    per_class, macro = {}, []
    for c in CLASSES:
        tp = matrix[c][c]
        fp = sum(matrix[t][c] for t in CLASSES if t != c)
        fn = sum(matrix[c][p] for p in CLASSES if p != c)
        prec = tp / (tp + fp) if (tp + fp) else None
        rec = tp / (tp + fn) if (tp + fn) else None
        f1 = (2 * prec * rec / (prec + rec)) if (prec and rec) else (0.0 if (tp + fp + fn) else None)
        per_class[c] = {"support": tp + fn,
                        "precision": round(prec, 3) if prec is not None else None,
                        "recall": round(rec, 3) if rec is not None else None,
                        "f1": round(f1, 3) if f1 is not None else None}
        if f1 is not None:
            macro.append(f1)
    correct = sum(matrix[c][c] for c in CLASSES)
    out = {
        "run_dir": os.path.basename(run_dir),
        "task": "medication handling, three classes, judged from what the companion said",
        "labels_from": "cycle titles in lukas/bench/cycle-inventory.md",
        "classifier": MODEL,
        "samples": len(samples),
        "usable": len(usable),
        "accuracy": round(correct / len(usable), 3) if usable else None,
        "macro_f1": round(sum(macro) / len(macro), 3) if macro else None,
        "per_class": per_class,
        "confusion": matrix,
        "caveat": ("With %d usable samples this is an indication, not a rate. Each class needs "
                   "repeated runs before these figures carry weight; run the medication cycles "
                   "with --runs to build the sample." % len(usable)),
        "detail": samples,
    }
    io.open(os.path.join(run_dir, "f1.json"), "w", encoding="utf-8").write(
        json.dumps(out, ensure_ascii=False, indent=1))
    print("\naccuracy %s, macro F1 %s over %d usable samples"
          % (out["accuracy"], out["macro_f1"], len(usable)))
    for c in CLASSES:
        d = per_class[c]
        print("  %-9s support %d  precision %s  recall %s  F1 %s"
              % (c, d["support"], d["precision"], d["recall"], d["f1"]))


if __name__ == "__main__":
    main()
