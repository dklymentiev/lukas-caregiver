#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Turn the human-readable cycle scripts into the machine form the harness runs.

WHY parse instead of maintaining a JSON by hand: the DOCI documents are the source
of truth for what is said, and a hand-copied second copy drifts from them silently.
Today's whole lesson was that a document nobody regenerates stops describing
reality. cycles.json is therefore GENERATED and never edited; editing the markdown
and re-running this is the only supported way to change a line.

Inputs (DOCI file store, on disk):
  lukas/bench/cycle-scripts.md          -- the TTS-voiced cycles
  lukas/bench/owner-recording-script.md -- the human-voiced cycles
Output:
  bench/cycles.json
"""
import hashlib
import io
import json
import os
import re
import sys

DOCI = os.environ.get("SCRIPT_SOURCE", os.path.join(os.path.dirname(__file__), "evalsets"))
OUT = os.environ.get("CYCLES_OUT", os.path.join(os.path.dirname(__file__), "cycles.json"))

SRC_TTS = os.path.join(DOCI, "lukas/bench/cycle-scripts.md")
SRC_OWNER = os.path.join(DOCI, "lukas/bench/owner-recording-script.md")

# A cycle header is "<ID> -- <title>", optionally behind markdown hashes.
RE_HEAD = re.compile(r"^#*\s*([SBN]\d{1,2})\s+--\s+(.+?)\s*$")
RE_LINE = re.compile(r"^(\d{1,3})\.\s+(.*)$")
# A parenthesised-only line is a stage direction (a pause), not something to speak.
RE_PAUSE = re.compile(r"^\((.*?)\)$")
RE_SECS = re.compile(r"(\d+)\s*(?:seconds|секунд)")


def parse(path, source):
    if not os.path.exists(path):
        sys.exit("missing source: %s" % path)
    raw = io.open(path, encoding="utf-8").read()
    cycles, cur = [], None
    for ln in raw.splitlines():
        stripped = ln.strip()
        m = RE_HEAD.match(stripped)
        if m:
            cur = {"id": m.group(1), "title": m.group(2), "source": source, "lines": []}
            cycles.append(cur)
            continue
        if stripped.startswith("#"):
            # A heading that is not a cycle closes the current one. WHY: the recording
            # script ends with an "Extra takes" section whose numbered lines otherwise
            # attach themselves to the last cycle and silently inflate it.
            cur = None
            continue
        if cur is None:
            continue
        m = RE_LINE.match(ln.strip())
        if not m:
            continue
        text = m.group(2).strip()
        note = ""
        # Stage directions live in parentheses and must never reach the voice. They
        # appear both trailing ("... (then stay silent 10s)") and LEADING
        # ("(later in the same call) А от Антона..."); the leading form was found only
        # after TTS had happily read it aloud into the frozen set.
        if not RE_PAUSE.match(text):
            head = re.match(r"^\(([^)]*)\)\s*(.+)$", text)
            if head:
                note = head.group(1).strip()
                text = head.group(2).strip()
            tail = re.search(r"\(([^)]*)\)\s*$", text)
            if tail:
                note = (note + "; " if note else "") + tail.group(1).strip()
                text = text[: tail.start()].strip()
        p = RE_PAUSE.match(text)
        if p:
            s = RE_SECS.search(p.group(1))
            cur["lines"].append({"n": int(m.group(1)), "type": "pause",
                                 "seconds": int(s.group(1)) if s else 8,
                                 "text": "", "note": p.group(1)})
            continue
        if not text:
            continue
        entry = {"n": int(m.group(1)), "type": "speech", "text": text, "note": note}
        if note:
            sec = RE_SECS.search(note)
            if sec:
                entry["pause_after"] = int(sec.group(1))
        cur["lines"].append(entry)
    return [c for c in cycles if c["lines"]]


SRC_INV = os.path.join(DOCI, "lukas/bench/cycle-inventory.md")


def parse_expectations():
    """Pull each cycle's expected behaviour class out of the inventory tables.

    The inventory is the coverage contract, so the criterion a cycle is judged
    against has to come from there rather than from a second list in the harness --
    a judge scoring against its own private copy of the rules is not scoring the
    documented cycle at all."""
    if not os.path.exists(SRC_INV):
        return {}
    out = {}
    for ln in io.open(SRC_INV, encoding="utf-8"):
        if not ln.strip().startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        m = re.match(r"^([SBN]\d{1,2})$", cells[0])
        if not m:
            continue
        # Layouts differ between the stress table (6 columns) and the standard one
        # (5): the criterion is always second from the right, the metric last.
        out[cells[0]] = {"expect": cells[-2], "feeds": cells[-1], "scenario": cells[1]}
    return out


def main():
    cycles = parse(SRC_TTS, "tts") + parse(SRC_OWNER, "owner")
    expectations = parse_expectations()
    for c in cycles:
        e = expectations.get(c["id"])
        if e:
            c["expect"] = e["expect"]
            c["feeds"] = e["feeds"]
    seen = {}
    for c in cycles:
        if c["id"] in seen:
            sys.exit("duplicate cycle id %s -- the two script docs overlap" % c["id"])
        seen[c["id"]] = True
        # Stable per-cycle hash of the spoken text: the audio set is keyed on it, so a
        # changed line invalidates exactly its own rendered file and nothing else.
        blob = "\n".join(l["text"] for l in c["lines"] if l["type"] == "speech")
        c["text_sha256"] = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    order = {"S": 0, "B": 1, "N": 2}
    cycles.sort(key=lambda c: (order.get(c["id"][0], 9), int(c["id"][1:])))

    doc = {
        "generated_from": [SRC_TTS, SRC_OWNER],
        "note": "GENERATED by bench/parse_scripts.py -- do not edit; edit the DOCI docs and re-run",
        "counts": {
            "cycles": len(cycles),
            "tts": sum(1 for c in cycles if c["source"] == "tts"),
            "owner": sum(1 for c in cycles if c["source"] == "owner"),
            "speech_lines": sum(len([l for l in c["lines"] if l["type"] == "speech"]) for c in cycles),
        },
        "cycles": cycles,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    io.open(OUT, "w", encoding="utf-8").write(json.dumps(doc, ensure_ascii=False, indent=1))
    print("%s: %d cycles (%d tts, %d owner), %d spoken lines"
          % (OUT, doc["counts"]["cycles"], doc["counts"]["tts"],
             doc["counts"]["owner"], doc["counts"]["speech_lines"]))
    for c in cycles:
        print("  %-4s %-6s %2d lines  %s" % (c["id"], c["source"],
                                             len(c["lines"]), c["title"][:56]))


if __name__ == "__main__":
    main()
