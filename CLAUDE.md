# Instructions for AI agents working in this repository

Read this before changing anything. It encodes decisions that are easy to undo by accident.

## What this is

A voice companion for an older adult who cannot use a screen, plus a family-facing loop. Two
services: `voice/` holds the live audio session with the speech model; `control-plane/` owns the
decisions we do not want a language model making. `docs/` follows a fixed structure — vision,
spec, architecture, roadmap, API reference, testing strategy, operations.

## Rules that override your defaults

**Do not tune a prompt against an evaluation set and report the score as a measurement.** The
labelled sets in `voice/bench/evalsets/` describe target behaviour. If you edit a system prompt
with those criteria in view, any subsequent score measures the prompt, not the product. Fixing the
product and re-measuring is fine; you must then label the run as post-change. Never relabel a test
case to move a number.

**Do not hardcode a value to make a check pass.** No branch that returns the expected output for a
known input. No prompt scaffolding that tells the model which tool to call in order to satisfy a
test. If a capability does not work, that is the finding — record it, do not paper over it.

**Every figure carries its sample size.** Write "82 of 100 lines exact" rather than "82%
accuracy". Percentages over small samples are indications, not rates.

**Never put a real person's data in the repository.** No real user IDs, no real email addresses in
seeds, no real transcripts. Fixtures are scripted material on a synthetic profile.

**Do not widen the conversation model's tool surface silently.** Identity, device trust, alerting
and deletion belong to the control plane. If you add a tool, state in your summary why a
persuasive sentence cannot abuse it.

## Before you say something works

Run it. `make criteria` is the fast gate (both services; it WRITES to the control plane you name). Any change to the websocket
transport, session or turn handling, the system prompt, tool definitions, or an external API call
also needs a live benchmark run — real model, real audio — before it can be called done. Mocked
tests have missed every production failure this project has had.

Report outcomes as they are. If a suite fails, quote the failure. If you skipped a step, say so.

## Conventions

- Documentation in English. Code comments explain *why*, not *what* — match the density around
  you.
- No emoji anywhere in code, output, or documentation. Use `[OK]`, `[ERROR]`, `[WAITING]`.
- `CHANGELOG.md` is written for someone who was not there: what broke, for whom, what happens now.
- The system prompt lives in `control-plane/personas/`, split into `core` and `body`. It is
  product surface, not a scratch pad: changes to it are behaviour changes and need measurement.
- Secrets come from `.env`, which is gitignored. `.env.example` documents every variable and
  contains no real value.

## Layout

```
voice/backend/main.py          transport, session, turns, tool surface, prompt assembly
voice/bench/                   evaluation harness and stored runs
voice/bench/evalsets/          labelled sets -- the source of truth for every metric
control-plane/app.py           service entry, registry seed, router mounting
control-plane/registry.py      identity, device trust, approval tokens
control-plane/memory.py        per-family store, typed facts, export and erase
control-plane/admin.py         caregiver panel, digests, alert delivery
control-plane/personas/        system prompt
control-plane/tests/           criteria suite
```
