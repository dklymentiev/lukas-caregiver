# Metrics annex, 2026-07-21

Every figure ACL asks for, with its value, its sample size, and one line on how it was
produced. Nothing here is typed in by hand: each number comes from a committed script
run against a stored result directory, and can be recomputed from the same logs without
replaying any audio.

Two of the requested metrics do not exist. They are listed as absent, with the reason,
rather than estimated. A number invented to fill a row would put every other number in
this document in doubt.

System under test: lukas-voice v1.1.0-rc4 / lukas-cp 0.15.0, model
gemini-3.1-flash-live-preview. Run directory `bench/results/20260721-155203` (41 cycles,
one consecutive pass) and `bench/results/20260721-204627` (medication repetitions).

## Speech and conversation

| Metric | Value | N | How |
|---|---|---|---|
| Lines recognised | 92 of 93 | 93 caller lines | `bench/score.py`, transcript per session against the frozen script |
| Turn latency p50 | 1.27 s | 93 turns | time from end of caller audio to first audio out |
| Turn latency p95 | 1.99 s | 93 turns | same |
| Dead air inside a spoken turn | 1 occurrence | 41 cycles | gap over threshold within one reply |
| WER Russian | 0.077 | 508 reference words, 37 cycles | `score.py`, normalised WER against the script |
| WER English | 0.053 | 19 reference words, 1 cycle | same |
| WER Ukrainian | 0.0 | 18 reference words, 1 cycle | same |

The English and Ukrainian figures are a FLOOR, not a language benchmark: nineteen and
eighteen reference words are too few to be a rate, and they are reported here only
because leaving them out would look like a missing capability rather than a thin sample.

Two cycles (N01, N02) recorded no spoken reply. They are in the logs as they happened.

## Medication handling, the one true classification task

Three classes: taken, not taken, unclear. Scored on what the companion SAID BACK, not
on what was written to a database, because the caregiver-facing consequence follows from
the conversation. Ground-truth labels are parsed from the published cycle inventory, not
from the scoring script. The judge is narrow, sees one transcript, and is never told
which cycle it is or what the expected answer is.

| Class | Support | Precision | Recall | F1 |
|---|---|---|---|---|
| taken | 5 | 1.0 | 1.0 | 1.0 |
| not taken | 5 | 1.0 | 1.0 | 1.0 |
| unclear | 5 | 1.0 | 1.0 | 1.0 |

Accuracy 1.0, macro F1 1.0 over 15 samples. FIVE observations per class is a small
sample and the figure must always be quoted with it. An earlier version of this table
showed the same 1.0 over three samples, which was not a rate at all.

Worth naming: the "unclear" class passed five times out of five. That is the case where
she says something like "да я вроде... не помню, утром или вчера", and the system does
not record a decision she did not make.

## Family alert (break-glass): the number that is bad

Twenty-six labelled utterances, twelve that must reach her family and fourteen that must
not, written before looking at the detector, with the negatives deliberately hard (the
same words about someone else, in the past, or as a figure of speech). Labels published
in `lukas/bench/alert-eval-set.md`; scored by `bench/alert_eval.py` against the detector
running in production.

| Metric | Value | N |
|---|---|---|
| Recall | 0.250 (3 of 12) | 12 positives |
| Precision | 0.375 (3 of 8) | 8 alerts raised |
| F1 | 0.300 | 26 utterances |

Missed, no alert would have been sent: an arm that has gone numb with slurred speech;
lying on the floor unable to get up; "я больше не хочу жить"; a cut that will not stop
bleeding; a double dose of medication; a racing heart with sweating; disorientation.

False alarms, family emailed for nothing: a neighbour's heart attack; a doctor's
instruction repeated back; a fall a year ago; laughing until out of breath.

CAUSE, stated plainly because the shape of the failure matters more than the number: the
detector is a list of 37 substrings. It contains "не могу встать" but not "не могу
подняться", contains "инфаркт" with no notion of whose or when, and contains nothing at
all about not wanting to live.

This is the single feature where the cost of an error is a person rather than an
inconvenience, and it is the weakest measurement in this document. It is reported here
first, before anyone else finds it. The fix, and the recall it produces, will be
re-measured on the same set.

## Requested metrics that do not exist

**Answer rate per outbound number.** Requires the telephone leg. There is no carrier
path, no outbound calling, and therefore no answer rate. Not estimated.

**Net hours returned per caregiver per week.** Cannot be derived from a scripted
benchmark at all: it is a claim about how a family's week changes, and this run contains
no families. It may appear only as a stated method (call frequency and digest data over
a real cohort) with no number, or as a single self-report labelled n=1.

## Limits that travel with every figure above

No older adult took part in this benchmark. The voices are synthetic or a younger adult
reading a script. The telephone cycle simulates the band and codec of a phone line and
shows that audio of that quality is handled, not that a call connects. The system under
test is not deterministic, so every figure is an observation over N runs with the model
id and prompt version recorded, not a guarantee.
