#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Task #2981: the shipped detector, not a copy of it.

interp_detect.py carries the logic AND its case table, but it is a standalone file: it
can pass while main.py, the code Нина actually reaches, does something else. This probe
lifts _detect_interpreter straight out of main.py, runs the same table against it, and
fails if the two ever disagree.

Extraction rather than import: importing main.py starts an application.
"""
import io
import os
import re
import sys

ROOT = os.environ.get("ROOT", "/opt/lukas-src")
MAIN = os.path.join(ROOT, "voice", "backend", "main.py")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import interp_detect as standalone  # the case table lives here

src = io.open(MAIN, encoding="utf-8").read()

start = src.find("_IL_LANG = {")
end = src.find("\nDB_PATH", start)
if start < 0 or end < 0:
    print("FAIL\tcould not locate the detector in main.py")
    sys.exit(1)

snippet = "import re\n" + src[start:end]
ns = {}
exec(compile(snippet, "main.py:detector", "exec"), ns)
shipped = ns.get("_detect_interpreter")
if shipped is None:
    print("FAIL\t_detect_interpreter not defined in the extracted region")
    sys.exit(1)

# The tables live in the __main__ block of interp_detect.py, so read them from its source
# rather than duplicating them here: two copies of a case list is how one of them rots.
det_src = io.open(os.path.join(HERE, "interp_detect.py"), encoding="utf-8").read()


def _table(name):
    m = re.search(r"^\s{4}%s = \[(.*?)^\s{4}\]" % name, det_src, re.S | re.M)
    if not m:
        print("FAIL\tcase table %s not found in interp_detect.py" % name)
        sys.exit(1)
    return eval("[" + m.group(1) + "]")


ENTER = _table("ENTER")
EXIT = _table("EXIT")
NEUTRAL = _table("NEUTRAL")

fails = 0
total = 0


def check(kind, text, want_mode, want_lang=None):
    global fails, total
    total += 1
    a_mode, a_lang = shipped(text)
    b_mode, b_lang = standalone.detect_interpreter(text)
    ok = a_mode == want_mode and (want_lang is None or a_lang == want_lang)
    agree = (a_mode, a_lang) == (b_mode, b_lang)
    if not (ok and agree):
        fails += 1
    detail = "main.py -> %s,%s" % (a_mode, a_lang)
    if not agree:
        detail += "  DISAGREES with interp_detect.py -> %s,%s" % (b_mode, b_lang)
    print("%s\t%s\t%r\t%s" % ("PASS" if ok and agree else "FAIL", kind, text, detail))


for text, lang in ENTER:
    check("ENTER", text, "enter", lang)
for text in EXIT:
    check("EXIT", text, "exit")
for text in NEUTRAL:
    check("NEUTRAL", text, None)

print("\n%d checked, %d failed" % (total, fails))
print("RESULT:", "PASS" if fails == 0 else "FAIL")
sys.exit(0 if fails == 0 else 1)
