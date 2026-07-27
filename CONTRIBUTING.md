# Contributing

Thank you for looking. This project is built for people who cannot see a screen and for the
families who worry about them, so a few of the rules below are stricter than usual.

## Ground rules specific to this project

**1. Never tune a prompt against an evaluation set and then report the score as a measurement.**

The evaluation sets in `voice/bench/evalsets/` describe target behaviour. If a change to a system
prompt is written with those criteria in view, the resulting score measures the prompt, not the
product. That is legitimate engineering — fix the product and re-measure — but the run must be
labelled as such. Do not report a post-tuning figure as if the prompt had been untouched. The same
goes for relabelling a case to make a number move: fix the system, never the label.

**2. Labels live in documents, not in code.**

`alert-eval-set.md`, `connection-eval-set.md` and the rest are published on purpose. A label
inside a scoring script can be quietly bent; a label in a document under review cannot. If you add
a metric, add its labelled set as a document first.

**3. Every figure carries its sample size.**

"97 of 100 lines returned a transcript, 82 of them exact" is a fact. "97% recognition" is a claim
that hides how it was counted. Percentages over a handful of lines are indications, not rates, and
must be written as such.

**4. The model does not get new powers by accident.**

Identity, device trust, alerting and deletion are control-plane operations. If your change adds a
tool to the conversation model's tool surface, say so explicitly in the pull request and explain
why a persuasive sentence cannot abuse it.

**5. No real person's data in the repository.**

No real user IDs, no real email addresses in seed data, no transcripts of real conversations. The
bench fixtures are scripted test material on a synthetic profile. Keep it that way.

## Development

```bash
cp voice/.env.example voice/.env
cp control-plane/.env.example control-plane/.env
docker compose up -d --build

make criteria     # 81-check criteria suite across both services
make bench        # 41-cycle live conversation benchmark (costs API usage)
make alert-eval   # family-alert precision and recall
```

`make bench` plays real audio into a live service against a real model. It costs money and takes
around half an hour. `make criteria` is the fast gate and is what you should run before every
pull request.

## The live benchmark gate

Unit-level checks do not catch this system's failure modes. The ones that hurt in production were
integration failures: one-way audio, a crashed phase silently skipped, a release note in the wrong
language dragging the whole reply into that language. None of them would fail a mocked test.

So: **any change that touches the websocket transport, session or turn handling, the system
prompt, tool definitions, or an external API call must pass a live benchmark run before it is
tagged a release candidate.** Real model, real audio, real reconnects. See
`docs/06-testing-strategy.md`.

## Pull requests

- One concern per pull request.
- Describe what you measured, not only what you changed. If a behaviour is claimed, name the run
  directory that shows it.
- Update `CHANGELOG.md`. Entries are written for a reader who was not there: what broke, for whom,
  and what now happens instead.
- Match the surrounding style. The codebase writes comments that explain *why*, not *what*; keep
  that.
- If a change alters what a caregiver can see or what is retained, say so in the pull request and
  bump `LUKAS_CONSENT_VERSION` if the disclosure wording changes.

## Reporting bugs

Include what the caller said or did, what happened, what should have happened, and the session ID
if you have one. Redact anything about a real person before you paste it.

## Licence

By contributing you agree that your contributions are licensed under the Apache License 2.0, the
same terms as the project.
