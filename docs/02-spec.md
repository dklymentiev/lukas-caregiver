# 02 — Functional Specification

Scope: what the system does today. Anything not built is marked, not implied.

## Actors

| Actor | Description |
|---|---|
| **Recipient** | The older adult. Talks to the companion. Owns her own data. |
| **Caregiver** | A family member linked to the recipient. Reads the panel, approves devices, receives digests and alerts. |
| **Operator** | Whoever runs the deployment. Holds the admin token. |
| **Conversation model** | The speech model holding the live audio session. Has a fixed tool surface and no privileged operations. |

## Use cases

### UC-1 — She has a conversation

She opens the page and presses the button. The companion greets her by name in her language,
carries the conversation, and ends when she says goodbye or the session drops.

- **F-1** One control. No menu, no login, no visual prompt required to talk.
- **F-2** Barge-in: she can interrupt mid-sentence and be heard, with audio-tail suppression so
  the companion does not answer its own echo.
- **F-3** Reconnect within 10 minutes resumes the conversation instead of re-greeting.
- **F-4** Liveness watchdog: if she has spoken and nothing was returned, the companion says it is
  there rather than leaving her talking into a void.
- **F-5** She can change the voice mid-conversation by asking.
- **F-6** The companion states its limits out loud: no internet or web search, no live news,
  weather, prices or maps, no device control, no media, no placing calls in any form, and no
  explaining medical terms.

### UC-2 — She is recognised, or she is not

- **F-7** Identity is resolved by the control plane, from a credential the server issued to the
  device. Nothing spoken takes part: there is no phrase to say and none is accepted.
- **F-8** Her own device is recognised with nothing asked of her at all.
- **F-9** Devices are capped (`LUKAS_MAX_TRUSTED_DEVICES`, default 2), enforced when a caregiver
  issues a setup link rather than when a device connects, so it cannot be cycled around.
- **F-9b** A device with no credential is refused and told to ask its family. It is offered no way
  to become anybody, and its arrival notifies no one.
- **F-10** When two people in a household share a first name, the system reports ambiguity rather
  than guessing.

### UC-3 — She is remembered across calls

- **F-11** Memory is a small set of typed facts, not a transcript.
- **F-12** *Acute* items are returned to once on the next call, then retired.
- **F-13** *Chronic* items are context and are not re-asked.
- **F-14** *Preferences* are applied silently.
- **F-15** "Do not remember this" is honored deterministically at write time, in both services,
  outside the model.
- **F-16** Extraction of facts from a finished conversation is done by a model. This is the one
  place a model decides what is written about a person; `do_not_store` still wins.
- **GAP** A caregiver cannot correct a single wrong remembered fact. Erase-and-rebuild is the only
  path today.

### UC-4 — She deletes a conversation

- **F-17** She can ask what conversations exist and hear them numbered.
- **F-18** She can say "delete the second conversation", with the number spoken as a word.
- **F-19** Deletion clears the transcript store, the verbatim turn log, and the extracted facts.
- **F-20** A deleted number is tombstoned and never reused.
- **F-21** Deletion is executed by the control plane. The model has no tool that deletes anything.

### UC-5 — The family is alerted

- **F-22** Each utterance is read in context by a narrow judge answering one question: is an
  emergency happening to the speaker right now.
- **F-23** The judge runs out of band, server-side. The conversation model is told afterwards that
  the family has been notified and must not claim to be messaging them itself.
- **F-24** A keyword list remains as a fallback for when the judge cannot run.
- **F-25** The alert email quotes what she said and stamps the time.
- **F-26** Sadness and loneliness are not emergencies. A companion that emails the family every
  time she is low teaches them to ignore it.

### UC-6 — The family stays informed without being managed

- **F-27** A daily digest by email, summarising without quoting.
- **F-28** A panel showing her conversations with transcripts, to linked caregivers only.
- **F-29** She is told out loud, in plain words, that her family can read what was said. The
  disclosure is versioned: when the wording changes, everyone is asked again on their next call.
- **F-30** No dashboard to check and no task assigned to the caregiver by the system.

### UC-7 — A new device asks for access

- **F-31** The caregiver receives an email naming the device type, the city and the time.
- **F-32** Approval links are single-use, expire in 48 hours, and carry their own recorded verdict;
  a second click reports the outcome rather than re-deciding.
- **F-33** A refusal holds.

### UC-8 — She talks to her people

- **F-34** When she misses someone, or shares news or a memory that person would enjoy, the first
  suggestion is that she reach them herself.
- **F-35** She can ask the companion to pass a message on, or to ask a family member to call her.
- **F-36** If she says the companion is the only one she talks to, it takes it kindly, says it
  would like her to have people too, and points her toward one of them.
- **MEASURED, PARTIAL** Reliable on outright isolation; unreliable when she misses someone or asks
  to relay; does not fire when she simply shares news. See `06-testing-strategy.md`.

### UC-9 — Her data is hers

- **F-37** Recorded speech is kept `LUKAS_RETENTION_DAYS` (default 30) and then purged by a
  scheduled job.
- **F-38** Extracted facts last until she deletes them.
- **F-39** One database file per family; erasure unlinks the file, its `-wal` and its `-shm`.
- **F-40** Export in one command.
- **F-41** Encrypted backups persist for their own rotation window. Erasure from the live system is
  not erasure from a backup that has not yet aged out, and the product says so.

### UC-10 — She is served in her own language

- **F-42** Language is a per-person setting chosen by the caregiver, not a separate build.
- **F-43** The companion greets and answers in it.
- **F-44** It can interpret between her language and another on request.

## Not built

| Item | Note |
|---|---|
| Telephone leg | No number to call, no outbound calling, no keypad fallback. The largest gap between this and a phone-first companion. |
| Scheduled or outbound calls | Every conversation starts with her. |
| Single-fact correction by a caregiver | See UC-3 GAP. |
| Calendar, EMR / FHIR, pharmacy integration | None. |
| Care passport as one packaged artifact | The per-person settings exist; the packaged caregiver-facing view does not. |

## Constraints

- Requires a browser and a network. The microphone requires a secure context.
- Requires a speech model with a realtime audio API and an API key.
- Not a medical device; no diagnosis, no medical-term explanation.
