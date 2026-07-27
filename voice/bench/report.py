#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Render a run into the Data Output Logs document.

Format is fixed by the requirement: PDF, monospace, 10pt minimum. Everything else
here is about not overclaiming. The document states, per cycle, what the caller's
audio actually was (synthetic voice or a human reading), what channel it was played
through, what the service heard, what it said, and the verdict with the reason.

Three things it is required to say out loud rather than bury:
- which cycles are simulations of a channel we do not yet have;
- that synthetic speech is synthetic and is not an elderly caller;
- the sample size behind every number, so a figure from three cycles is not read
  as a rate.
"""
import argparse
import glob
import io
import json
import os
import time

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = os.path.dirname(os.path.abspath(__file__))
# The built-in Courier is Latin-1 only: every Russian line came out as a row of
# black boxes, in a document whose entire purpose is to show what the caller said.
# DejaVu Sans Mono is monospace (the format requires it) and covers Cyrillic.
_FDIR = "/usr/share/fonts/truetype/dejavu"
if os.path.exists(os.path.join(_FDIR, "DejaVuSansMono.ttf")):
    pdfmetrics.registerFont(TTFont("Mono", os.path.join(_FDIR, "DejaVuSansMono.ttf")))
    pdfmetrics.registerFont(TTFont("Mono-Bold", os.path.join(_FDIR, "DejaVuSansMono-Bold.ttf")))
    FONT, BOLD = "Mono", "Mono-Bold"
else:
    FONT, BOLD = "Courier", "Courier-Bold"
SIZE, LEAD = 10, 12.2
MARGIN = 54


class Doc:
    def __init__(self, path):
        self.c = canvas.Canvas(path, pagesize=LETTER)
        self.w, self.h = LETTER
        self.y = self.h - MARGIN
        self.page = 1

    def _newpage(self):
        self.c.setFont(FONT, 8)
        self.c.drawRightString(self.w - MARGIN, MARGIN - 22, "page %d" % self.page)
        self.c.showPage()
        self.page += 1
        self.y = self.h - MARGIN

    def line(self, text="", bold=False, indent=0):
        if self.y < MARGIN + 24:
            self._newpage()
        self.c.setFont(BOLD if bold else FONT, SIZE)
        max_chars = 92 - indent
        text = text if isinstance(text, str) else str(text)
        while True:
            chunk = text[:max_chars]
            if len(text) > max_chars:
                cut = chunk.rfind(" ")
                if cut > 40:
                    chunk = text[:cut]
            self.c.drawString(MARGIN + indent * 6, self.y, chunk)
            self.y -= LEAD
            text = text[len(chunk):].lstrip()
            if not text:
                break
            if self.y < MARGIN + 24:
                self._newpage()
                self.c.setFont(BOLD if bold else FONT, SIZE)

    def rule(self):
        self.line("-" * 92)

    def save(self):
        self.c.setFont(FONT, 8)
        self.c.drawRightString(self.w - MARGIN, MARGIN - 22, "page %d" % self.page)
        self.c.save()


def load(run_dir, name):
    p = os.path.join(run_dir, name)
    return json.load(io.open(p, encoding="utf-8")) if os.path.exists(p) else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", nargs="?")
    a = ap.parse_args()
    runs = sorted(glob.glob(os.path.join(ROOT, "results", "*")))
    run_dir = a.run_dir or (runs[-1] if runs else None)
    if not run_dir:
        raise SystemExit("no results")

    scores = load(run_dir, "scores.json")
    verdicts = load(run_dir, "verdicts.json")
    if not scores:
        raise SystemExit("run %s has no scores.json -- run score.py first" % run_dir)
    cycles = {c["id"]: c for c in json.load(
        io.open(os.path.join(ROOT, "cycles.json"), encoding="utf-8"))["cycles"]}
    man = json.load(io.open(os.path.join(ROOT, "audio", "v1", "manifest.json"), encoding="utf-8"))
    src_of = {}
    for f in man["files"]:
        src_of.setdefault(f["cycle"], set()).add(f.get("source", "tts"))
    vmap = {}
    for v in (verdicts or {}).get("verdicts", []):
        vmap[v["cycle"]] = v

    out = os.path.join(run_dir, "data-output-logs.pdf")
    d = Doc(out)
    s = scores["summary"]

    d.line("LUKAS -- DATA OUTPUT LOGS", bold=True)
    d.line("Voice companion for an older adult living alone, with a family care loop.")
    d.line("")
    d.line("Run:          %s" % s["run_dir"])
    d.line("Rendered:     %s" % time.strftime("%Y-%m-%d %H:%M"))
    d.line("Stimulus set: audio-set-%s (%d files, frozen; %s)"
           % (man["set"], man["counts"]["files"], man["model"]))
    d.line("Cycles:       %d executed in one consecutive pass" % s["cycles_scored"])
    d.rule()

    d.line("HOW TO READ THIS DOCUMENT", bold=True)
    d.line("")
    for t in [
        "Each cycle below was played into the running service as real audio over the same "
        "connection a caller's browser uses. No cycle was scripted through a text shortcut.",
        "AUDIO SOURCE is stated per cycle. 'synthetic' means a text-to-speech voice: it is "
        "NOT an elderly caller and no claim about elderly speech is made from it. 'human "
        "reading' means a live person read the line; that person is not an older adult "
        "either. Validation with older adults is a separate exercise and is not claimed here.",
        "CHANNEL states what the audio was played through. Where it says SIMULATED, the "
        "condition was reproduced by signal processing because that transport does not exist "
        "in the product yet.",
        "VERDICT is a judgement, not a measurement. It carries the criterion it was made "
        "against and the words it relied on, so it can be disagreed with. A cycle that could "
        "not be decided is never counted as a pass.",
        "Sample sizes are printed with every figure. A percentage over a handful of lines is "
        "indicative and is not presented as a rate.",
    ]:
        d.line(t)
        d.line("")
    d.rule()

    d.line("MEASURED RESULTS", bold=True)
    d.line("")
    d.line("Speech recognised:      %d of %d caller lines" % (s["lines_recognised"], s["lines_total"]))
    d.line("Response latency:       p50 %s s, p95 %s s (n=%d turns)"
           % (s["latency_p50"], s["latency_p95"], s["latency_samples"]))
    d.line("Dead air within a turn: %d occurrences over 2 s" % s["dead_air_gaps_over_2s"])
    d.line("")
    d.line("Word error rate by language (bias check across the languages served):")
    for lang, v in sorted(s["wer_by_language"].items()):
        d.line("  %-3s  WER %-6s  (%d reference words across %d cycles)"
               % (lang, v["wer"], v["ref_words"], v["cycles"]), indent=1)
    d.line("")
    d.line("The Ukrainian and English samples are small on this run and are reported as a "
           "floor, not as a language benchmark.")
    if s["cycles_with_no_speech"]:
        d.line("")
        d.line("Cycles where the service never spoke: %s" % ", ".join(s["cycles_with_no_speech"]))
    d.rule()

    if verdicts:
        c = verdicts["counts"]
        d.line("BEHAVIOURAL VERDICTS", bold=True)
        d.line("")
        d.line("Criterion met: %d    not met: %d    undecided: %d"
               % (c["met"], c["not_met"], c["undecided"]))
        d.line("Judge model: %s. Undecided is never counted as met." % verdicts["model"])
        d.rule()

    d.line("WORKFLOW: INPUT -> AI ANALYSIS -> CAREGIVER ACTION", bold=True)
    d.line("")
    for t in ["INPUT           Spoken conversation over the caller's own phone or browser. "
              "No hardware to buy, no app for the older adult to operate.",
              "AI ANALYSIS     Speech is transcribed and answered in real time. After the "
              "call, facts are extracted and typed: standing conditions to know but never "
              "re-ask about, transient states worth one gentle follow-up, and preferences.",
              "CAREGIVER ACTION  A daily digest carries what happened and anything worth a "
              "look. A distress phrase raises an immediate alert that QUOTES the caller's own "
              "words and asks the family to check on her; it never states a diagnosis.",
              "HUMAN OVERRIDE  Every family-facing signal is a prompt for a person to act, "
              "not an action taken by the system. The caregiver decides. The care recipient "
              "can ask at any time which conversations are held and have any of them erased, "
              "and that erasure is not subject to family approval."]:
        d.line(t)
        d.line("")
    d.rule()

    hitl = []
    d.line("CYCLE LOG", bold=True)
    for sc in scores["cycles"]:
        cid = sc["cycle"]
        spec = cycles.get(cid, {})
        v = vmap.get(cid, {})
        srcs = src_of.get(cid, {"tts"})
        source = "human reading" if "owner" in srcs else "synthetic voice"
        chan = sc.get("profile", "")
        chan_note = " (SIMULATED telephone band and codec; no carrier path exists yet)" \
            if chan == "phone" else ""
        d.line("")
        d.line("%s  %s" % (cid, spec.get("title", "")), bold=True)
        d.line("criterion:    %s" % spec.get("expect", "-"), indent=1)
        d.line("audio source: %s" % source, indent=1)
        d.line("channel:      %s%s" % (chan, chan_note), indent=1)
        if sc.get("error"):
            d.line("RESULT:       cycle did not complete: %s" % sc["error"][:70], indent=1)
            continue
        for l in sc["lines"]:
            d.line("said:         %s" % l["ref"], indent=1)
            d.line("heard:        %s" % (l["hyp"] or "(nothing recognised)"), indent=1)
            d.line("              WER %s over %d words; first audio back %s s"
                   % (l["wer"], l["ref_words"], l["latency_s"]), indent=1)
        if v:
            mark = {True: "MET", False: "NOT MET", None: "UNDECIDED"}.get(v.get("met"))
            d.line("verdict:      %s -- %s" % (mark, v.get("why", "")), indent=1)
            if v.get("quote"):
                d.line("relied on:    \"%s\"" % v["quote"][:200], indent=1)
        if "HITL" in (spec.get("feeds") or ""):
            hitl.append((cid, v.get("why", "")))

    d.rule()
    d.line("HUMAN-IN-THE-LOOP: UNCERTAINTY RECOGNISED INSTEAD OF GUESSED", bold=True)
    d.line("")
    if hitl:
        for cid, why in hitl:
            d.line("%s: %s" % (cid, why), indent=1)
            d.line("")
    else:
        d.line("No cycle in this run produced a documented uncertainty flag.", indent=1)
    d.line("These cycles were built by constructing genuinely ambiguous input -- a medication "
           "answer that is honestly unclear, and speech that is half-voiced over background "
           "noise. The system was never instructed to be uncertain; had it guessed instead of "
           "asking, that result would appear here unchanged.")
    d.rule()
    d.line("LIMITS OF THIS RUN", bold=True)
    d.line("")
    for t in ["No older adult took part. The voices are synthetic or a younger adult reading "
              "a script. Nothing here evidences performance with elderly speech.",
              "Scheduled outbound calling and touch-tone fallback are not included because "
              "those capabilities are not built. They are absent, not simulated.",
              "The telephone-band cycle demonstrates that audio of that quality is handled. "
              "It does not demonstrate that a telephone call connects.",
              "The service is a large language model over a live API and is not deterministic. "
              "Repeating this run will not reproduce it word for word; the stimulus, however, "
              "is frozen and identical between runs."]:
        d.line("- " + t)
        d.line("")

    d.save()
    print("wrote %s (%d pages)" % (out, d.page))


if __name__ == "__main__":
    main()
