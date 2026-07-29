# Lukas

A voice companion for older adults who cannot use a screen, and a loop that keeps their family
informed.

One button in the middle of the page. She presses it and talks, in her own language, which a
caregiver sets for her. There is no menu to navigate, no app to install, and no new device to buy.
That is what makes it usable for a blind or low-vision user, where a standard phone assistant is
not.

Self-hosted and open source. The only running cost is the underlying voice-model usage.

---

## What it does

**For the older adult**

- Talks in her own language; the caregiver picks it, the companion keeps to it.
- Understands what she ASKS FOR in her own language too -- deleting a conversation, saying yes or
  no, signing out, asking for something to be repeated, turning interpreting on. This used to be
  Russian and Ukrainian only, because it ran on word lists, and a word list does not scale to the
  next fifty languages. It is now a classification the companion makes for every other language,
  which costs those callers a fraction of a second per turn; Russian and Ukrainian still answer
  from the lists and wait for nothing.
- Remembers across calls as a few typed facts, not a transcript. An acute complaint is returned to
  once on the next call; a chronic condition is kept as context and not re-asked.
- Lists her conversations out loud, numbered, and deletes any of them when she says the number as
  a word. The deletion clears every store, and the number is retired rather than reused.
- Reads what she points the phone at. She says "look", aims, and hears what is written:
  a price, an expiry date, a label. Built for the shop, where her magnifier is not in her
  bag; at home the magnifier is better and this does not pretend otherwise. Accuracy is
  NOT MEASURED yet, and the eval set is written before the prompt is tuned.
- Interprets between her language and another.
- Carries a message to her family, or asks a family member to call her.
- Says out loud what it cannot do: no internet, no news, no weather, no phone calls, no explaining
  medical terms.

**For the family**

- A daily email digest.
- An alert when a conversation signals an emergency, quoting what she said, with the time.
- A panel showing her conversations.
- A one-time setup link to enrol her phone, issued from the panel; and an email if an enrolled
  device later calls from somewhere it has never called from before.

## What it deliberately is not

- **There is no telephone leg.** It runs in a browser. There is no number to call it, it cannot
  call out, and there is no keypad fallback.
- No scheduled or outbound calls. Every conversation starts with her.
- No calendar, EMR/FHIR, or pharmacy integration.
- Not a medical device. It does not diagnose, and it will not explain a medical term.

## Architecture in one paragraph

Three parts. The **voice service** holds the live audio session with the speech model. The
**control plane** — our code — owns the decisions we do not want a language model making: who is
calling, which devices may call, what is remembered, when the digest goes out, when the family
is alerted, and deletion. The **memory store** keeps one SQLite file per family, so erasing a
family is deleting a file.

A persuasive sentence spoken into the microphone cannot grant access, raise an alert, or delete
anything. Two things make that true rather than one: the conversation model has no tool that does
any of those, and nothing spoken takes part in deciding who is calling. A device is admitted by a
credential the server issued and the page cannot read, put there when a caregiver opened a
one-time setup link on it. An earlier version did accept a spoken phrase, and matched it badly
enough that a long list of ordinary words was accepted as anybody; that is why the sentence above
is now about the whole path and not only about the model. See [SECURITY.md](SECURITY.md) for what
holds, and for the limitations that remain.

See [docs/03-architecture.md](docs/03-architecture.md).

## Quick start

Requires Docker, Docker Compose, and a Google Gemini API key with access to the native-audio
model.

```bash
git clone <this repo> lukas && cd lukas

cp voice/.env.example voice/.env
cp control-plane/.env.example control-plane/.env
# edit both: at minimum GOOGLE_API_KEY, LUKAS_ADMIN_TOKEN, ADMIN_SESSION_SECRET

docker compose up -d --build
```

Then open `http://localhost:8001/` for the companion and `http://localhost:8030/admin` for the
caregiver panel.

The control-plane image compiles the per-family memory store from source as part of its build,
from a pinned upstream tag, so a clean clone builds without any artefact you have to be given.
The build needs network access for that one fetch.

The microphone requires a secure context: `localhost` works as-is, any other host needs HTTPS.
See [docs/07-operations.md](docs/07-operations.md) for a real deployment.

## Repository layout

```
voice/            conversation service -- live audio session, browser front end
  backend/        FastAPI app, websocket transport, session and turn handling
  frontend/       the one-button page
  bench/          evaluation harness: cycles, runner, scorer, judge
  bench/evalsets/ the labelled sets the metrics are scored against
  tests/          probes and smoke tests
control-plane/    identity, device trust, memory, digests, alerts, deletion
  personas/       system prompt, split into core and body
  tests/          criteria suite (device credential, route guard, privacy criteria)
docs/             vision, spec, architecture, roadmap, API, testing, operations
deploy/           reference compose files for a reverse-proxied deployment
```

Two procedures sit in the root: [RELEASING.md](RELEASING.md) for cutting a release, and
[DEPLOY.md](DEPLOY.md) for putting one on the machine a real person uses. The second exists
because the user of this system cannot read an error message and will not report a fault.

## Where things live

The repository is not the whole story. Three things the harness needs are deliberately not in
it, and knowing where they are is the difference between a release gate and an afternoon.

| What | Where | Why there |
|---|---|---|
| Source of truth | this repository, branch `main` | the only place code is authored |
| Deployment checkout | `/opt/lukas-src` on the hosting VPS | what is built and shipped from |
| Production runtime | `/opt/lukas` on the same host | the tree the running containers were built from |
| Staging runtime | `/opt/lukas-staging` | the only stack the criteria suite and the benchmark may be pointed at; both WRITE |
| Benchmark asset store | `bench/audio/`, `bench/noise/`, `bench/owner-raw/` on the `hq` server, under the legacy voice-service tree | large, licence-bound, or recorded by a person; all three are in `.gitignore` |
| Run archive | `bench/results/` in that same tree | full transcripts of scripted sessions, never published |

Two rules follow from this, and both were learned the expensive way.

**Never re-render the stimulus to make the harness run.** `gen_audio.py` will happily produce a
fresh set on a machine that has none, and the run that follows is measured against different
audio than every run before it. It cannot be compared with anything, which is the one thing a
benchmark is for. Copy the frozen set from the asset store instead:

```bash
# from the machine holding the assets, into the deployment checkout
scp -r bench/audio bench/noise bench/owner-raw "$DEPLOY_HOST":/opt/lukas-src/voice/bench/
```

**Archive the run back.** The suite must be run where the containers are, so runs are produced on
the deployment host and belong in the one archive. Copy the new `results/<stamp>` directory back
to the asset store when the release is cut, or the next release has nothing to compare against.

The `hq` tree is the service's former home and is frozen at 1.1.0-rc10. Read it for the assets
and the run history; do not author code there. There is also an open-source publishing copy on
that machine, which is a destination, not a source.

## Evaluation

Measurement lives in the repository, not in a slide. The labelled sets are published in
`voice/bench/evalsets/` on purpose: a label kept inside a scoring script can be quietly bent until
the number improves, a label in a document cannot.

| What | How | Result on the reference run |
|---|---|---|
| Family alert | 26 labelled utterances, 12 alert / 14 quiet, negatives written before reading the detector | keyword list recall 0.250, precision 0.375 -> context judge recall 0.917, precision 1.000 |
| Conversation quality | 41 scripted cycles played in as audio over degraded channels, judged afterward | 28 of 41 criteria met; 96 of 99 lines returned a transcript, 72 exact; latency p50 1.18 s, p95 2.02 s (run `20260729-030024`) |
| Language | recognition across six languages including a non-Latin script; eight everyday situations in each of four of them | CER 0.004-0.022 on the eight-line languages; reply in the caller's language 29 of 32 |
| Medication confirmation | three classes, five repeats of one scenario each | precision / recall / F1 = 1.0 on 15 observations (an indication, not a rate) |
| Reliability | criteria suite across both services | 138 passing, 0 failing, 9 not automated, 0 phases crashed |

The three failures that stood here for several releases -- a typed fact not mirrored with its
session tag, and the two deletion checks that depend on that tag -- now pass: `A1-cp`, `C3a-voice`
and `C5` all report PASS on the 1.2.1 gate run. The row above is what the suite printed, not a
figure carried forward.

The conversation-quality figure went down, from 31 of 41 on an earlier run to 28, and the shipped
build it was compared against scored 27 on the same stimulus and the same judge (`20260729-033402`).
A single run per side with a model as judge moves by a few either way; it is quoted here because it
is what the run said, not because it flatters the release.

Reproduce with `make bench` and `make criteria`. Numbers move between runs where a model is the
judge; the harness stores every run locally so a figure can be re-derived without replaying the
audio. Stored runs are **not** published: they are full transcripts of scripted sessions, and a
reader cannot tell scripted material from a real conversation by looking at it. Run the harness
and you get your own. See [docs/06-testing-strategy.md](docs/06-testing-strategy.md).

## Privacy posture

- No audio is written to disk anywhere in either service.
- Recorded speech is kept for `LUKAS_RETENTION_DAYS` (default 30) and then purged by a scheduled
  job. Extracted facts last until the user deletes them. The audit log records that an action
  happened and to whom, never what was said, so nothing in it outlives that window by carrying
  her words.
- "Do not remember this" is honored at write time, deterministically, in both services: the voice
  service never builds the entry, and the control plane drops it before writing, so the guarantee
  belongs to the store rather than to the order the services happen to be called in.
- One database file per family. Erasure unlinks the file, its `-wal` and its `-shm`.
- Export is one command.
- Encrypted backups persist for their own rotation window; erasure from the live system is not
  erasure from a backup that has not yet aged out. Say so to your users.

See [SECURITY.md](SECURITY.md) and [docs/07-operations.md](docs/07-operations.md).

## Cost

There is no licence fee and no per-seat charge. The cost of running it for one family is the voice
model's usage, billed by the minute of conversation. In the reference deployment one older adult
held about 202 minutes of conversation over roughly three months, recorded at **$2.58** total —
under a dollar a month at the rates the code applies. A daily habitual user costs more, and still
lands well under one paid caregiver-hour.

## Status

Version 1.2. Running in a real home since 30 March 2026 with one older adult, on her own phone,
which she operates herself. This is a small deployment and the documentation says so wherever a
number depends on it. The roadmap is in [docs/04-roadmap.md](docs/04-roadmap.md).

## Licence

Apache License 2.0. See [LICENSE](LICENSE).
