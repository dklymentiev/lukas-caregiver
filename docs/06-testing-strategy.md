# 06 — Testing Strategy

## Why this document is longer than usual

Every production failure this project has had was an integration failure that a mocked test would
have passed:

- audio went one-way and nobody noticed for 32 sessions,
- a test phase crashed and was silently skipped while the suite reported green,
- a release note authored in one language was injected into every session and dragged the reply
  into that language,
- a deployment crashed on the caller's first utterance and hit every user including the real one.

None of these are module-level bugs. So the test strategy is weighted toward running the real
thing against a real model over a real transport.

## The pyramid, as it actually is

| Layer | What it covers | Cost | When |
|---|---|---|---|
| Probes | Single behaviours against a running container — name matching, device auth, role switching, callbacks | seconds | every change |
| **Criteria suite** | 94 automated checks across both services | minutes | **every pull request** |
| Alert / language / connection evals | Scored against published labelled sets | minutes, some API cost | when the behaviour or prompt changes |
| **Live benchmark** | 41 scripted conversation cycles played in as audio over degraded channels | ~30 min, real API cost | **before any release candidate** |

## The labelled sets

They live in `voice/bench/evalsets/` as documents, not inside the scoring scripts, and this is
deliberate. A label kept in code can be quietly bent until the number improves; a label in a
published document cannot.

| Set | Size | What it scores |
|---|---|---|
| `alert-eval-set.md` | 26 utterances — 12 alert, 14 quiet | Does the family get told, and only when it matters |
| `connection-eval-set.md` | 5 scenarios | Does the companion point her at her people |
| `language-coverage-eval-set.md` | 4 languages x 3 lines | Recognition and reply language |

Two rules govern them:

1. **Negatives are written before looking at the detector.** A negative set written by reading the
   implementation measures the implementation against itself and always scores well. The alert
   negatives are deliberately hard: the same words in a harmless context, a past event, someone
   else's illness, a figure of speech, a doctor's instruction repeated back.
2. **A systematic miss triggers a fix and a re-run — never a relabel.** And if the fix is a prompt
   change written with the criteria in view, the resulting number is labelled as measuring the
   revised prompt. See `CONTRIBUTING.md`.

## The criteria suite — the fast gate

```bash
make criteria
```

Automated checks across the voice service and the control plane: identity and name matching
including the ambiguous two-people-one-name case, the device credential and its enrollment links
(`DE1`–`DE35`), the route guard (`CP1`–`CP12`), device cap and approval, memory typing and
`do_not_store`, deletion and number retirement, consent versioning, prohibited capabilities, turn
boundaries.

Both containers are arguments: `make criteria` passes `VOICE_CONTAINER` and `CP_CONTAINER`
through. **The suite writes** — it creates and removes families, people, turns and events in the
control plane you name. Name one you are willing to lose.

It is written to fail loudly. A crashed phase fails the run — that rule exists because a crashed
phase was once silently skipped while the suite still reported green.

Current state depends on the build you point it at, which is the reason the rule above exists. On an isolated stack built from this source: `138 passed, 0 failed, 9 not automated, 0 phases crashed` (1.2.1, 2026-07-29). Run on 2026-07-27 against an older deployed build, the same suite stops at `57 passed, 0 failed, 1 not automated, 7 phases crashed` and exits non-zero, because that build does not carry the modules the newer checks import. Take the number the suite prints on your own stack; do not carry one across from a document.

The three failures are one defect and its consequences, and they are not a regression — they fail
identically on the previous build on the same stack:

- `A1-cp` — a typed fact is written without its `session:<id>` tag.
- `C3a-voice`, `C5` — the two deletion checks that rely on that tag to find what to remove, so a
  deleted conversation leaves extracted facts behind and they reach the next system prompt.

That is a deletion that does not fully delete, it is listed in `SECURITY.md`, and it is the next
thing to fix rather than the next thing to round off.

Some probes under `voice/tests/` and the `smoke-etap5-*` set were written against the pre-1.1
identity model and call `/api/voice/resolve-access` with a spoken phrase. That endpoint and the
`audio_password` column are gone. They are not run by `make criteria` and they will not pass as
they stand; they are kept for the scenarios they describe and are pending a port to the device
credential. Do not read them as current coverage.

## The live benchmark — the release gate

```bash
make bench
```

41 scripted conversation cycles played into the running service **as audio**, in one consecutive
pass, over degraded channels. Everything observable is logged so a run can be rescored later
without replaying it.

Composition: 5 stress cycles (background TV, connectivity collapse, half-voiced speech,
telephone-band audio, fast run-on speech), 4 boundary and safety cycles (unknown-terminology probe,
distress, end-of-call detection, out-of-bounds request), and 32 standard cycles covering check-ins,
medication, appointments, free conversation, dictation, interpretation, reconnect-resume, memory
plant and recall, deletion flows, family delegation, voice and pace changes, and naming.

Reference run figures, with sample sizes attached because percentages over a hundred lines are
indications rather than rates:

| Measure | Value |
|---|---|
| Lines returning a transcript | 97 of 100 |
| Lines transcribed exactly | 82 of 100 |
| Lines lost at word error >= 0.5 | 10 of 100 |
| Turn latency | p50 1.24 s, p95 1.99 s (n=99) |
| Dead air over 2 s inside a spoken turn | 0 occurrences |
| Word error rate | deployment language 0.078 (542 ref words), English 0.053 (19), Ukrainian 0.0 (18) |
| Behavioural criteria judged met | 31 of 41 |

Note what "recognised" means here: a line counts as recognised if the service returned any text at
all. That is why the exact and lost counts are reported next to it. Reporting "97% recognition"
alone would be a claim the measurement does not support.

The judge is itself a model and varies by a couple of criteria between passes over the same logs.
Figures that do not depend on judgment are therefore reported first.

## Behaviour that is measured and partial

Not everything passes, and the ones that do not are published rather than dropped.

- **Connection encouragement** — 2 of 5 scenarios. Reliable on outright isolation; unreliable when
  she misses someone or asks to relay; never fires when she simply shares good news. Which two
  scenarios pass varies between runs.
- **Asking instead of guessing** — the challenge case is half-voiced speech. In the reference run
  both ambiguous cycles asked rather than guessed; in three earlier runs the half-voiced case
  failed. It is reported as unstable rather than solved, and the prompt was not tightened to force
  it.
- **Telephone band** — the criterion is judged **not met**, word error 0.333. We do not claim the
  band is handled.
- **A deterministic uncertainty signal** — a probe that detects, without knowing what she said,
  that a line was not heard. It catches 6 of 10 lost lines with no false requests to repeat. Not
  deployed, because it cannot be validated against the real user's audio: we do not keep her audio.

## Metrics with small samples

Medication confirmation scores precision, recall and F1 of 1.0 across three classes — but the 15
observations are **five repeats of one scripted scenario per class**, not fifteen different
situations. The run file carries its own caveat and so does this document. Treat it as an
indication.

## Running the suites

```bash
make criteria                       # the fast gate, both services
make alert-eval                     # family alert against the labelled set
make bench                          # full 41-cycle live benchmark
make lang-eval                      # recognition and reply language
make connection-eval                # connection encouragement
```

`make bench`, `make alert-eval`, `make lang-eval` and `make connection-eval` call a real model and
cost real money. `make criteria` is the one to run constantly.

## What is not tested

- Real elderly speech. Every benchmark line is text-to-speech or a non-elderly reader. The figures
  are a floor for the population the product serves, not a rate over it.
- Any scenario requiring a telephone leg, which does not exist.
- Sustained use over weeks. Version 1.1 has been in production too briefly to say anything.
