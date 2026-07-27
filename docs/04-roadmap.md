# 04 — Roadmap

Phases with exit gates. A phase is not done because the code exists; it is done when its gate
passes.

## Where we are

**R0 — Companion in one real home. DONE.**
In production since 30 March 2026 with one older adult, on her own phone, which she operates
herself. Version 1.0 ran fourteen weeks; version 1.1 replaced it on 21 July 2026.

What R0 produced, and what it exposed:

- 116 sessions, 94 carrying speech, 1,360 turns, ~202 minutes of connected time over 20 distinct
  days.
- 65 of those 116 sessions (56%) were failed or aborted connects under thirty seconds or two
  turns. Median session length 34.75 seconds. That is the headline finding of R0 and the entire
  reason R1 exists.
- The most distressing failure was one-way audio across 32 sessions: she greeted and spoke into a
  void for as long as two and a half minutes.
- Her use was not daily — twenty days across fourteen weeks, in bursts. We have not yet shown a
  companion that becomes a habit.

**R1 — Reliability rebuild. DONE (1.1).**
Liveness watchdog, reconnect-resume, barge-in with tail suppression, criteria suite that fails
loudly on a crashed phase, backups plus restore drill.
*Gate:* the criteria suite passes across both services; a live 41-cycle benchmark completes in one
consecutive pass. **Passed.**

**R2 — Measure what was never measured. DONE.**
The family alert had never been scored. A labelled set of 26 utterances, negatives written before
reading the detector, showed the shipped keyword list at recall 0.250 / precision 0.375. Replaced
with a context judge at recall 0.917 / precision 1.000.
*Gate:* every headline claim has a labelled set, a stored run, and its misses printed. **Passed.**

## Next

**R3 — The telephone leg. PLANNED.**
The largest gap between what this is and what a phone-first companion would be. A carrier number
bridged into the same session loop, so that a person who cannot or will not open a browser can
still be reached.
*Gate:* a call connects from a real handset; word error on telephone-band audio is measured and
published; answer rate per number is measured. Today the benchmark's telephone-band cycle is
judged **not met** at word error 0.333, and we do not claim the band is handled.

**R4 — Caregiver-facing gaps. PLANNED.**
Correcting a single wrong remembered fact. A care passport packaged as one artifact rather than a
set of per-person settings. Both are named gaps in `02-spec.md` today.
*Gate:* a caregiver can fix one fact without erasing the profile, and two contrasting profiles can
be shown side by side.

**R5 — Pilot cohort. PLANNED.**
20 to 50 families, reached through organisations serving older adults and limited-English
families, with the current design partner continuing as the first user.
*Gate:* the family time budget is measured over a pilot week — caregiver-facing messages and panel
sessions per family per day across seven days, with an end-of-week self-report. Today this is
**not measured** and no number is offered; a scripted benchmark cannot produce it.

**R6 — Habit. PLANNED.**
R0 showed use in bursts, not as a habit, and the reliability work in R1 was aimed at the most
likely cause. Whether it worked is unknown: 1.1 has been in production since 21 July and its
usage history is too short to offer as evidence.
*Gate:* a cohort shows sustained use over eight weeks without the connect-failure pattern of R0.

## Deliberately not on the roadmap

- Outbound or scheduled calls. Every conversation starts with her, by design.
- Camera, wearable, or passive listening of any kind.
- Diagnosis, triage, or medical-term explanation.
- A caregiver-facing dashboard that creates a daily task. The digest is push; there is nothing to
  check.

## Standing gate for every release

Any change touching the websocket transport, session or turn handling, the system prompt, tool
definitions, or an external API call must pass a **live benchmark** — real model, real audio, real
reconnects — before it is tagged a release candidate. Unit-level checks have missed every
production failure this project has had. See `06-testing-strategy.md`.
