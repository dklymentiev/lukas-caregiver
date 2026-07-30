# Changelog

Entries are written for a reader who was not there: what broke, for whom, and what happens now
instead. Component-level history is in `voice/CHANGELOG.md` and `control-plane/CHANGELOG.md`.

The format follows [Keep a Changelog](https://keepachangelog.com/). Versions are the voice
service's; the control plane is versioned separately.

## [1.3.0] - 2026-07-30

The conversion path for devices trusted under the old client-chosen-identifier scheme is
gone, along with everything that existed to serve it: two HTTP routes, the server-side
conversion inside the websocket, the `device_secret` message, the page-load claim, and
the `LEGACY_ENROLL_CUTOFF` setting whose empty value silently meant "closed" and cost a
real user a day of access.

A device now gets its credential one way: a caregiver issues a setup link from the panel
and it is opened once on the device. That is the whole story, which matters most for
somebody cloning this repository: a fresh deployment never had a device under the old
scheme, so every line above was dead weight it would have had to read, configure and
trust. An unauthenticated route that mints an identity is not something to ship to people
who have no use for it.

If you are upgrading an installation that still has devices carrying a fingerprint rather
than a secret, convert them before taking this release: they cannot convert afterwards
and will need a fresh setup link each.

## [1.2.2] - 2026-07-30

A device could be trusted and still arrive unenrolled on every single visit, and on
2026-07-29 that finally locked a real user out of her own phone for a day.

Three faults were stacked. nginx sent the whole `/api` prefix to the control plane, so
eight routes belonging to the voice service answered 404 from the outside -- including
both ways a device can obtain its credential, the setup link and the legacy conversion.
The socket therefore converted the device server-side on every visit, which looked like
working software: eight conversions for one device inside forty minutes read as ordinary
traffic. And the credential the socket minted was handed to the page in a `device_secret`
message that nothing in the page had ever read, so it was dropped on the floor. When a
container recreate left `LEGACY_ENROLL_CUTOFF` empty, the conversion answered "closed",
the crutch went, and there was nothing underneath it.

What happens now instead: the page claims a cookie on load, and any connection that
verifies hands the credential back over HTTP where a normal response can store it. The
device is enrolled once and stays enrolled.

Also here: a probe that checks every browser-facing route through the public URL, which
is the one place nothing looked at, and a startup line stating whether the conversion
window is open, because an empty setting silently meaning "closed" is what hid this.

The legacy conversion path itself is still in place and is removed in the next release,
once every trusted device carries a secret.

## [1.2.1] - 2026-07-29

Camera looks that failed now say so instead of going quiet, a single translation request no longer
switches him into interpreter mode, the camera is listed among the things he can do, and a second
unowned session can no longer open and be billed. Detail in
[voice/CHANGELOG.md](voice/CHANGELOG.md).

## [1.2.0] - 2026-07-28

The camera: she points the phone at a label and he reads it out. Details, including what is
still unmeasured about it, are in `voice/CHANGELOG.md`. The same day found and fixed the
reason a real user had been locked out for twenty-four hours: an old device could not convert
itself because the conversion lived in a page her phone was serving from cache.

## [Unreleased]

### Security

Two independent reviews were commissioned before publication -- one application security, one
personal data -- and both returned "do not publish". What follows is their findings, closed. The
reports drove the work; nothing here was found by the people who wrote the code.

- **A device is enrolled, not self-declared.** The device identifier used to be a UUID the browser
  generated for itself and kept in `localStorage`, presented as proof of who was calling. It was a
  bearer token the holder chose: anyone who learned one became her, from any machine. A device is
  now created only when a caregiver, signed in to the panel, issues a one-time link and opens it on
  that device. The credential is generated server-side, stored only as a hash, delivered in an
  HttpOnly cookie the page cannot read, and rotated on every page load. Two endpoints that handed
  the old identifier out, unauthenticated, are gone.
- **The spoken access phrase is deleted.** It was compared as an unordered set of words above a
  threshold, so a long enough list of ordinary words matched any stored phrase whose words it
  contained -- and the comparison ran across every household in the deployment, unthrottled and
  unlogged, reachable from speech over the public endpoint. It is not tightened; it is removed,
  along with the column that stored it. Stored values are cleared on first start after the
  upgrade. A sentence a microphone can hear is not a secret.
- **The `Remote-User` header is no longer an identity.** It was accepted as proof of who was
  calling, with no trusted-proxy allowlist and nothing stripping it, against a control plane that
  shipped a resolvable identity by default. The same header also decided whose transcript a session
  was filed under, which made it a way to write invented conversations into the record a family
  reads.
- **The legacy prompt-side access mode is deleted.** In that mode the secret was written verbatim
  into the system prompt and the language model was asked to judge whether the caller had said it.
  It was the code default; only the shipped compose files set the safer one.
- **The control plane authenticates.** Twenty-seven routes answered anybody who could reach the
  port, including reading and erasing a person's memory, forging an emergency alert, and queueing
  words to be spoken aloud to her. Every route is now classified public, caregiver-session or
  service-to-service; an unclassified route is refused; the service will not start without
  `LUKAS_SERVICE_TOKEN`; and the interactive docs and schema are not served.
- **The device cap is enforced when a link is issued**, not when a device connects. The old check
  counted rows currently marked trusted, so signing out and back in restored a device without
  re-checking it. Signing out now destroys the credential, and requires the device's own.
- **The approval email can no longer be written by the person it describes.** The "Where" line came
  from a client-supplied address, unvalidated, and was printed verbatim when the lookup was off --
  so an attacker could make it read like the caregiver's own city. The address is validated as an
  IP literal or shown as unknown, and only a validated value reaches the third-party lookup.
- **Approve and refuse are POST from a confirmation page.** They were GET links that acted on
  fetch, which mail scanners, link previewers and prefetchers follow: whichever was fetched first
  consumed the single-use token and decided for the caregiver.
- **`debug.html` is out of the public mount.** The whole frontend directory was mounted at
  `/static`, so the debug console was served to anybody beside the gate that protected it -- and
  that page opened a session with no identity, on the operator's metered speech key.

### Added
- Open-source release under the Apache License 2.0: `LICENSE`, `NOTICE`, and an SPDX
  identifier plus copyright line in every first-party source file; contributor and
  security policy; agent instructions; and the `docs/` set (vision, spec, architecture,
  roadmap, API reference, testing strategy, operations).
- The labelled evaluation sets ship inside the repository at `voice/bench/evalsets/`. They were
  previously read from a path outside the tree, which meant the harness could not run on a clean
  clone.
- Self-contained `docker-compose.yml` and a `Makefile` for the common suites.
- The memory store is built from source as part of the control-plane image, pinned to a released
  tag, with its licence recorded in `NOTICE`. It used to be copied in as a binary that was not in
  the repository, so `docker compose up --build` -- the quick start in the README -- did not work
  for anybody, and the component holding everything remembered about a person had no published
  source and no licence entry.
- Acceptance criteria for the new work, runnable: `DE1`-`DE35` for the device credential and
  `CP1`-`CP12` for control-plane authentication.

### Changed
- The first family admin is seeded from `SEED_ADMIN_*` environment variables instead of a
  hardcoded person.
- Benchmark and test helpers resolve paths relative to the repository instead of a deployment
  host.

### Removed
- A one-off memory-repair script written for a specific incident on a specific account.
- A one-off migration script that carried a production family identifier and a stale access
  phrase.
- An internal bridge to an unrelated agent that has nothing to do with this product.
- Stored benchmark runs. They are full transcripts of scripted sessions; published next to a
  real deployment they are indistinguishable from real conversations. The harness and the
  labelled sets ship, so anyone can produce their own.

### Security
- Probes require `TEST_ACCESS_PHRASE` from the environment and fail loudly without it. The
  earlier version of this entry claimed literals were gone while a literal fallback remained;
  it was wrong when written.
- The control plane refuses to start when `ADMIN_SESSION_SECRET` is unset, instead of falling
  back to a placeholder.
- Live infrastructure is no longer carried as code defaults: mail relay, panel base URL and
  host allowlist, the forwarding bridge, and the control-plane URL now default to empty or to
  an in-stack address. Capability forwarding defaults to off and verifies TLS when enabled.
- `VOICE_ACCESS_MODE` defaults to `registry`. The legacy mode wrote the access phrase into the
  system prompt and asked the model to judge it.
- The evaluation stack binds the voice service to loopback rather than every interface.
- Fixture and prompt personas use invented names, and the identifiers and phrases that pointed
  at a real deployment have been removed. Two independent reviews were commissioned before
  publication; their findings are the reason for most of the entries above.

### Known, unfixed at this revision
- The spoken-phrase matcher scores an unordered set of words and is not scoped to one family.
- The voice service trusts a `Remote-User` request header as verified identity.
- Most control-plane endpoints are unauthenticated and rely on network placement.
- The device fingerprint is a client-chosen value, and the trusted-device cap can be bypassed
  by cycling logout and login.
See [SECURITY.md](SECURITY.md). These are the reason this revision is not published.

## [1.1.0] — 2026-07-21

The reliability rebuild. Version 1.0 ran for fourteen weeks in one real home and the production
data said plainly what was wrong: 65 of 116 sessions were failed or aborted connects, and in 32 of
them the audio went one way while she greeted and spoke into a void for as long as two and a half
minutes.

### Added
- **Liveness watchdog.** If she has spoken and nothing came back, the companion says it is there
  instead of leaving her talking to silence.
- **Reconnect-resume.** A reconnect within ten minutes continues the conversation instead of
  starting over with a greeting.
- **Barge-in with audio-tail suppression**, so she can interrupt and be heard without the
  companion answering its own echo.
- **Context-reading family alert.** A narrow judge reads each utterance and answers one question:
  is an emergency happening to the speaker right now.
- **Device approval by a human.** Beyond two trusted devices, a further one waits for a caregiver
  to approve it by email; the email names the device type, the city and the time, and the link is
  single-use with a 48-hour expiry.
- **Deletion by spoken number**, with the number retired rather than reused, clearing the
  transcript store, the verbatim turn log and the extracted facts.
- **Versioned disclosure.** She is told out loud that her family can read what was said; when the
  wording changes, everyone is asked again on their next call.
- **Criteria suite** of 81 automated checks across both services, written to fail the run on a
  crashed phase.
- **Restore drill** alongside the encrypted daily backups.

### Changed
- **The family alert was replaced, not tuned.** The shipped keyword list was scored for the first
  time against 26 labelled utterances whose negatives were written before anyone looked at the
  detector: recall 0.250, precision 0.375. It was silent on an arm gone numb with slurred speech,
  on lying on the floor unable to get up, and on "I do not want to live"; it emailed the family
  about a neighbour's heart attack and about laughing until out of breath. The context judge scores
  recall 0.917 and precision 1.000 on the same set. One miss remains and is published: a stomach
  that has hurt since the previous day, which the judge reads as ongoing rather than acute. The
  keyword list stays as a fallback for when the judge cannot run.
- Memory is typed rather than transcribed: acute items are returned to once, chronic ones are kept
  as context and not re-asked, preferences are applied silently.
- Language became a per-person setting applied from the profile rather than a deployment default.

### Fixed
- Text injected into a session — release notes, announcements — is now gated on the profile
  language. Previously a note authored in one language was sent into every session regardless of
  the caller's language and dragged the whole reply into that language.
- A test phase that crashed used to be skipped while the suite still reported green.
- A release crashed on the caller's first utterance and reached every user, including the real
  one. The live benchmark gate in `RELEASING.md` exists because of it.

### Known gaps
- No telephone leg: no number to call, no outbound calls, no keypad fallback.
- A caregiver cannot correct a single wrong remembered fact.
- Connection encouragement is measured and partial: 2 of 5 scenarios, and which two varies between
  runs.
- Telephone-band audio is not handled; the benchmark cycle for it is judged not met at word error
  0.333.

## [1.0.0] — 2026-03-30

First production deployment: one older adult, in her own home, on her own phone, operating it
herself. One button, voice only, her own language. Daily digest, family messages, and a keyword
family alert that had never been measured.

Fourteen weeks of it produced the data that became version 1.1.
