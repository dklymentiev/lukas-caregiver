# 03 — Architecture

## Shape

```
[ Older adult ]                                  [ Family caregiver ]
 one button, voice only                           email + panel
      |  audio                                          ^
      v                                                 |  digest, alert email,
[ Voice service ]  <---- audio ---->  [ speech model ]   |  device-approval link
 live audio session, tool surface                        |
      |                                                  |
      |  events: turns, access requests, alerts          |
      v                                                  |
[ Control plane  (our code) ] <----- approve / refuse device,
 identity, device trust, memory,      read panel, erase everything
 digest schedule, family alert, deletion
      |
      v
[ Memory store ]
 one .db file per family
 erase = delete the file
```

Three components, one rule: **the model is not in the path for access, safety, or deletion.**

## Components

### Voice service (`voice/`)

Holds the live audio session. Speech in, speech out. FastAPI, one websocket for the browser and
one to the speech model, with the session, turn and transcript handling in `backend/main.py`.

It does not decide who the caller is and it does not decide whether to alert anyone. It emits
events to the control plane and asks it questions.

The conversation model's entire tool surface is: `send_message`, `whats_new_with_her`,
`leave_message_for_her`, `ask_family_to_call`, `check_messages`, `set_voice`,
`list_conversations`, `end_call`. There is no tool that grants access, raises an alert, or deletes
anything. That is the enforcement, not the prompt.

### Control plane (`control-plane/`)

The decisions our code owns:

| Decision | Where | Deterministic? |
|---|---|---|
| Who is calling | `enroll.py` — a server-issued device credential, stored as a hash | yes |
| Which devices may call | `enroll.py` — one-time links, cap at issue, revocation | yes |
| What is remembered | `memory.py` — typed store; extraction by a model, `do_not_store` enforced outside it | partly |
| When the digest is sent | `admin.py` + a scheduled job | yes |
| When the family is alerted | a separate judge model, invoked out of band, delivered by the control plane | no — a model reads, our code delivers |
| Deletion | `memory.py` — unlinks the family file | yes |

Two of those six involve a model. Both are named here rather than glossed: memory extraction is a
model reading a finished conversation, and the alert judge is a model reading one utterance in
context. Neither is reachable from the conversation model's tool surface, and neither can grant
access.

### Memory store

One SQLite file per family under `FAMILIES_DIR` (`/data/families`). Erasing a family means
unlinking `.db`, `-wal` and `-shm`. No model runs on this path.

Typed facts, not transcripts. Each fact carries a type — acute, chronic, preference — and the type
determines behaviour: acute is returned to once, chronic is context and not re-asked, preference
is applied silently.

## Design decisions

**DD-01 — Access decided outside the model, and outside speech.**
The caller is talking to a language model, and a language model can be talked into things. So
identity is resolved server-side — but the first version of that resolved it from a spoken phrase,
which only moved the problem: a phrase is audible to whoever is in the room, and the matcher
accepted an unordered bag of words. Identity now comes from a credential the server generates,
which the browser cannot read and never chose. The legacy prompt-side path, which wrote the secret
into the system prompt and asked the model to judge it, is deleted rather than defaulted away.

**DD-02 — The alert is decided out of band.**
The first implementation was a keyword list, which measured recall 0.250 and precision 0.375 on a
labelled set: it stayed silent on an arm gone numb with slurred speech and on someone lying on the
floor unable to get up, while emailing the family about a neighbour's heart attack. It was replaced
by a narrow judge that reads each utterance in context and answers one question. Recall 0.917,
precision 1.000 on the same set. The keyword list stays as a fallback for when the judge cannot
run, because it fires in the same second and the judge does not.

**DD-03 — One database file per family.**
Crypto-erase becomes a file deletion rather than a fleet of DELETE statements across shared
tables, and a family's data has an obvious blast radius. Cost: cross-family queries are
application-level.

**DD-04 — Typed memory instead of transcripts.**
A transcript is a liability and a poor input. A handful of typed facts is enough to make a
companion feel continuous, and it is auditable by a human in one screen.

**DD-05 — Language is a per-person setting.**
The speech model handles most languages, so language belongs in the profile rather than in a
build. Cost: any text the system injects into a session — release notes, announcements — must be
gated on the profile language, or it drags the reply into the wrong language. This was a real
production regression and is the reason the gate exists.

**DD-06 — Deleted conversation numbers are retired.**
If she deletes number two, number two is not reassigned. Cost: the audit trail of what was deleted
is thinner than it could be.

**DD-07 — A device exists because a caregiver made it exist.**
Access with nothing asked of her is the point of the product; a device that can add itself is not.
Every device comes from a one-time link issued in the panel, and the cap is checked at that moment
rather than at connection time — the earlier design checked it on connect, which a client could
sidestep by signing out and back in. The device row records who enrolled it, so an anomaly on it
notifies that person rather than a search across the deployment.

## Data stores

| Store | Contents | Retention |
|---|---|---|
| Voice service SQLite | identity, sessions, message logs, verbatim turns | `LUKAS_RETENTION_DAYS` (default 30), scheduled purge |
| Family stores | typed facts, one `.db` per family | until deleted by the user |
| Control-plane SQLite | people, families, devices, approval tokens, events | operational |

No audio is written to disk anywhere in either service.

Backups: encrypted daily archives of all three stores, with a restore drill. An erase from the
live system does not reach a backup that has not yet aged out; this is stated to users rather than
hidden.

## Failure modes we design against

| Failure | Mitigation |
|---|---|
| One-way audio — she speaks into a void | Liveness watchdog: user utterance without returned audio within a bound triggers the companion to speak |
| Failed connect / redial storms | Reconnect resumes within 10 minutes instead of re-greeting |
| The companion answers its own echo | Audio-tail suppression around barge-in |
| A crashed test phase reported as green | The criteria suite fails the run on a crashed phase |
| A persuasive caller | No privileged tool exists to abuse |
| An injected string in the wrong language | Profile-language gate on injected text (DD-05) |
