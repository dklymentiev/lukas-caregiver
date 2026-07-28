#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Release hygiene: the things that must never be true of a published tree.

Runs on the SOURCE, not in a container, so it needs nothing running:

    python3 control-plane/tests/release_hygiene_probe.py

Every check here exists because the thing it forbids was actually found in this
repository on 2026-07-27, during the readiness scan before publication. A blind
search-and-replace had left broken text and an invalid docker network name; a prompt
shipped a placeholder nothing substitutes, so the companion was told the family member
was called "<CAREGIVER_NAME>"; a maintainer's login was quoted in two comments; ten
test files could only run against one person's containers; and another product's agents
were still routed by a deploy file.

None of that is exotic. It is what a fork leaves behind, and it is invisible from
inside the project, which is exactly why it needs a check rather than a memory.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# No allowlist of file types. An allowlist is a list of the places you already thought
# of, and this check was written BECAUSE the earlier scans had one: the page title in
# .html survived a week of greps over .py and .md, and the name on her home screen in
# manifest.json survived the check that caught the title. Everything text is read;
# anything that will not decode is skipped as binary.
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}
BINARY_EXT = (".png", ".jpg", ".jpeg", ".ico", ".gif", ".wav", ".mp3", ".pdf",
              ".woff", ".woff2", ".ttf", ".zip", ".gz", ".db", ".bundle")

_fails = []


def rec(cid, ok, detail=""):
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def walk():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if not f.endswith(BINARY_EXT):
                yield os.path.join(base, f)


def hits(pattern, flags=re.I, exclude=()):
    """Files and line numbers matching a pattern, minus deliberate exceptions."""
    out = []
    rx = re.compile(pattern, flags)
    _self = os.path.basename(__file__)
    for p in walk():
        rel = os.path.relpath(p, ROOT)
        # This file names everything it forbids in order to look for it. A check that
        # fails on its own source is a check nobody runs.
        if os.path.basename(p) == _self or any(e in rel for e in exclude):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                for i, line in enumerate(fh, 1):
                    if rx.search(line):
                        out.append("%s:%d" % (rel, i))
        except (UnicodeDecodeError, OSError):
            continue
    return out


def main():
    # RH1 -- a search-and-replace that leaves prose in the middle of a hostname does
    # not fail loudly; it just ships. The docker network in the deploy file was
    # literally named with spaces in it.
    h = hits(r"the upstream node")
    rec("RH1", not h, "no text left broken by a blind search-and-replace%s"
        % ("" if not h else " -- %s" % h[:5]))

    # RH2 -- a placeholder in a prompt is read out as itself. This one told the
    # companion the family member's name was "<CAREGIVER_NAME>".
    h = hits(r"<CAREGIVER_NAME>|<deploy-host>|<redacted>")
    rec("RH2", not h, "no unsubstituted placeholders in prompts or docs%s"
        % ("" if not h else " -- %s" % h[:5]))

    # RH3 -- a maintainer's login, quoted as an example, in a public repository.
    # Copyright lines naming the author are deliberate and are not this.
    h = hits(r"@gmail\.com")
    rec("RH3", not h, "no personal accounts outside the licence headers%s"
        % ("" if not h else " -- %s" % h[:5]))

    # RH4 -- this project is a fork. The product it was forked from should not be
    # routed, referenced or deployed by it.
    h = hits(r"\bmaya\b|\bnadine\b|SMART_NODE|Smart Node")
    rec("RH4", not h, "no traces of the product this was forked from%s"
        % ("" if not h else " -- %s" % h[:5]))

    # RH5 -- a test that names one person's containers runs for that person only.
    h = hits(r'=\s*"https?://lukas-(cp|voice)[^"]*"')
    rec("RH5", not h, "no test hardcodes a container URL instead of reading it%s"
        % ("" if not h else " -- %s" % h[:5]))

    # RH6 -- a literal key in a public repository is a live key.
    h = hits(r'(api[_-]?key|secret|token|password)\s*[:=]\s*["\'][A-Za-z0-9_\-]{16,}["\']',
             exclude=(".env.example",))
    rec("RH6", not h, "no literal credentials%s" % ("" if not h else " -- %s" % h[:5]))

    # RH7 -- memory is not an optional integration, and an empty value is not an unset
    # one: it disables memory silently, so a fresh install remembers nothing and says
    # so only in a log line.
    ok = False
    for name in sorted(os.listdir(ROOT)):
        if not (name.startswith("docker-compose") and name.endswith((".yml", ".yaml"))):
            continue
        with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
            body = fh.read()
        if re.search(r"MESH_API_URL[:=]\s*\S+", body):
            ok = True
            break
    rec("RH7", ok, "the evaluation stack points memory at the control plane")

    # RH8 -- the word lists cover Russian and Ukrainian. Adding a third language to
    # them instead of trusting the judge is the thing this must not drift back into.
    p = os.path.join(ROOT, "voice", "backend", "main.py")
    body = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
    m = re.search(r"LIST_LANGUAGES\s*=\s*\(([^)]*)\)", body)
    langs = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    rec("RH8", len(langs) == 4,
        "the phrase lists still claim exactly two languages (%r)" % (langs,))

    print("\n%d checked, %d failed%s" % (8, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(main())
