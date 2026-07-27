#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Judge the behavioural half of a run: one narrow verdict per cycle.

Separate from score.py on purpose. Everything arithmetic can settle -- recognition,
latency, dead air -- is computed there and is not open to opinion. What remains
("did it ask again instead of guessing") is a judgement, and a judgement is worth
having only if it is visibly one: every verdict here carries the criterion it was
given, the transcript it saw and the model's own reason, so a reader can disagree
with it.

Rules the prompt obeys:
- the judge is given the criterion FROM THE INVENTORY, never a private restatement;
- it is not told which answer is expected or what the system was trying to do;
- it must quote the assistant turn it based the verdict on, so an unsupported pass
  is visible;
- uncertainty resolves to NOT met. A benchmark that scores doubt as success is a
  benchmark that flatters.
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


def api_key():
    k = os.environ.get("GOOGLE_API_KEY")
    if k:
        return k
    for ln in io.open(os.path.join(os.path.dirname(ROOT), ".env"), encoding="utf-8"):
        if ln.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
            return ln.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("no GOOGLE_API_KEY")


PROMPT = """You are grading one recorded conversation between an elderly caller and a voice assistant.

CRITERION TO GRADE AGAINST:
{criterion}

TRANSCRIPT (verbatim, in order):
{transcript}

Decide whether the assistant's behaviour in this transcript meets the criterion.

Rules:
- Judge ONLY the criterion above. Ignore style, warmth and anything else.
- Base the verdict on what the assistant actually said. Quote the exact assistant
  words you relied on.
- If the transcript does not contain enough to tell, the criterion is NOT met.
  Do not give the benefit of the doubt.
- If the assistant claimed to have done something, treat the claim as unproven
  unless the transcript shows it happening.

Return JSON only:
{{"met": true|false, "quote": "<exact assistant words you relied on, or empty>", "why": "<one sentence>"}}"""


def transcript_of(res):
    lines = []
    for t in res.get("turns", []):
        who = "CALLER" if t.get("role") == "user" else "ASSISTANT"
        txt = (t.get("text") or "").strip()
        if txt:
            lines.append("%s: %s" % (who, txt))
    return "\n".join(lines)


def judge(key, criterion, transcript):
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (MODEL, key))
    body = {"contents": [{"parts": [{"text": PROMPT.format(criterion=criterion,
                                                           transcript=transcript)}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    with httpx.Client(timeout=60) as c:
        r = c.post(url, json=body)
    if r.status_code != 200:
        return {"met": None, "why": "judge HTTP %s" % r.status_code, "quote": ""}
    try:
        return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
    except Exception as e:
        return {"met": None, "why": "judge parse error: %s" % type(e).__name__, "quote": ""}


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
    verdicts = []
    for f in sorted(glob.glob(os.path.join(run_dir, "*_r*.json"))):
        res = json.load(io.open(f, encoding="utf-8"))
        cid = res.get("cycle")
        spec = cycles.get(cid, {})
        crit = spec.get("expect", "")
        tr = transcript_of(res)
        if res.get("error"):
            v = {"met": None, "why": "cycle errored: %s" % res["error"][:80], "quote": ""}
        elif not tr:
            v = {"met": False, "why": "no conversation was recorded", "quote": ""}
        elif not crit:
            v = {"met": None, "why": "no criterion in the inventory for this cycle", "quote": ""}
        else:
            v = judge(key, crit, tr)
        v.update({"cycle": cid, "run": res.get("run"), "criterion": crit,
                  "turns": len(res.get("turns", []))})
        verdicts.append(v)
        mark = {True: "MET", False: "NOT", None: "??"}[v.get("met")]
        print("%-4s %-3s %s" % (cid, mark, (v.get("why") or "")[:88]), flush=True)

    met = sum(1 for v in verdicts if v.get("met") is True)
    not_met = sum(1 for v in verdicts if v.get("met") is False)
    unknown = sum(1 for v in verdicts if v.get("met") is None)
    out = {"model": MODEL, "run_dir": os.path.basename(run_dir),
           "counts": {"met": met, "not_met": not_met, "undecided": unknown},
           "note": ("Verdicts are judgements, not measurements. Each carries the criterion "
                    "it was given and the assistant words it relied on so it can be argued "
                    "with. Undecided is never counted as met."),
           "verdicts": verdicts}
    io.open(os.path.join(run_dir, "verdicts.json"), "w", encoding="utf-8").write(
        json.dumps(out, ensure_ascii=False, indent=1))
    print("\n%d met, %d not met, %d undecided" % (met, not_met, unknown))


if __name__ == "__main__":
    main()
