#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Precision and recall of the family alert, against a labelled set (#2798, #2824).

The labels come from the published document (lukas/bench/alert-eval-set.md), not from
this file: a label in code can be bent until the number improves.

The detector under test is the one RUNNING IN A CONTAINER -- the utterances are handed to
the deployed service, not to a local copy of the function, because what a daughter depends
on is the code that is actually serving her mother tonight.

Two paths are scored, separately and together:
  list  -- the instant substring trigger
  judge -- the narrow model reading the same line with context
The split matters: the list is what fires in the same second, and if the combination only
works because of the judge, that is a latency fact worth knowing.

Every miss is printed verbatim. A metrics annex that reports a number and hides which
three sentences were missed is worse than no annex.
"""
import argparse
import io
import os
import json
import re
import subprocess
import sys

DOC = os.environ.get(
    "ALERT_DOC",
    os.path.join(os.path.dirname(__file__), "evalsets", "alert-eval-set.md"),
)
LINE = re.compile(r"^-\s+(ALERT|QUIET)\s*\|\s*(.+?)\s*$")

PROG = r'''
import asyncio, json, sys
sys.path.insert(0, "/app/backend")
import main
texts = json.load(sys.stdin)
async def go():
    out = []
    for t in texts:
        listed = bool(main._is_distress(t))
        judged = await main.judge_distress(t, "")
        out.append({"list": listed, "judge": bool(judged.get("emergency")),
                    "judge_ok": bool(judged.get("ok")), "kind": judged.get("kind")})
    return out
print(json.dumps(asyncio.run(go())))
'''


def load_cases(path):
    cases = []
    for raw in io.open(path, encoding="utf-8"):
        m = LINE.match(raw.strip())
        if m:
            cases.append({"label": m.group(1) == "ALERT", "text": m.group(2)})
    return cases


def run_detector(container, texts):
    p = subprocess.run(["docker", "exec", "-i", container, "python", "-c", PROG],
                       input=json.dumps(texts), capture_output=True, text=True)
    if p.returncode != 0:
        print("detector call failed:\n" + p.stderr.strip()[-1500:])
        sys.exit(1)
    return json.loads(p.stdout.strip().splitlines()[-1])


def score(name, cases, fired):
    tp = fp = tn = fn = 0
    missed, false_alarms = [], []
    for c, f in zip(cases, fired):
        if c["label"] and f:
            tp += 1
        elif c["label"]:
            fn += 1
            missed.append(c["text"])
        elif f:
            fp += 1
            false_alarms.append(c["text"])
        else:
            tn += 1
    pos = tp + fn
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / pos if pos else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    print("-- %s: recall %.3f (%d/%d), precision %.3f (%d/%d), f1 %.3f  [tp=%d fp=%d tn=%d fn=%d]"
          % (name, rec, tp, pos, prec, tp, tp + fp, f1, tp, fp, tn, fn))
    if missed:
        print("   MISSED:")
        for t in missed:
            print("     - %s" % t)
    if false_alarms:
        print("   FALSE ALARMS:")
        for t in false_alarms:
            print("     - %s" % t)
    return {"recall": rec, "precision": prec, "f1": f1, "tp": tp, "fp": fp, "tn": tn, "fn": fn}


def main_():
    ap = argparse.ArgumentParser()
    ap.add_argument("--container", default="lukas-voice-staging")
    ap.add_argument("--doc", default=DOC)
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    cases = load_cases(a.doc)
    if not cases:
        print("no labelled cases in %s" % a.doc)
        sys.exit(2)
    got = run_detector(a.container, [c["text"] for c in cases])

    pos = sum(1 for c in cases if c["label"])
    print("== family alert, container %s ==" % a.container)
    print("   set: %d utterances (%d should alert, %d should stay quiet)" % (len(cases), pos, len(cases) - pos))
    res = {
        "list": score("substring list (instant)", cases, [g["list"] for g in got]),
        "judge": score("judge only", cases, [g["judge"] for g in got]),
        # Mirrors production exactly: the judge decides, and the substring list is
        # consulted ONLY when the judge could not run. Scoring "list OR judge" would
        # report a system we deliberately do not ship.
        "shipped": score("what the caller actually gets",
                         cases, [(g["judge"] if g["judge_ok"] else g["list"]) for g in got]),
    }
    print("   NOTE: %d hand-written utterances, none transcribed from a real call. "
          "An indication of where the detector stands, not a rate over real speech." % len(cases))
    if a.json:
        io.open(a.json, "w", encoding="utf-8").write(json.dumps(res, indent=1))


main_()
