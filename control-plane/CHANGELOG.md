# Changelog -- lukas-cp

Lukas 1.1 control plane. Serves staging and production.
Format follows Keep a Changelog. No git remote yet (repo-home is an open owner decision).

## [0.18.0] - 2026-07-23  (a ward named in any case is still found)

### Fixed
- The caregiver message tool matched a spoken recipient name by SUBSTRING, which fails on inflecting languages: in Russian the genitive of a name does not contain the nominative, so a caregiver who named the person in an oblique case was told she was not in his care, even though `caregiver/context` and the endpoint both listed her. Recipient names are now resolved by `registry.resolve_recipient_by_name`: prefix/stem dominant, full fuzzy only when near-exact, with an ambiguity guard, so every case form of a name reaches it and stays clear of a different name that merely shares letters. `POST /api/caregiver/announce` uses it; a message is still never sent to a guess.

### Added
- `tests/name_match_probe.py` in the nightly: every case of a name resolves, an unrelated name resolves to nobody, and two wards with the same name go ambiguous rather than guessed.

## [0.17.1] - 2026-07-22  (a caregiver hears what changed)

### Added
- `person.notes_seen_version` and `POST /api/person/notes-seen`: which release a person has already been told about, kept on the person row rather than in memory, because a caregiver has no memory blob and this is a fact about the account.
- `resolve-access` returns the marker, so the voice side can decide at session start whether this is the first call on a new version.

## [0.17.0] - 2026-07-22  (one browser, two people)

### Added
- A caregiver can be recognised BY VOICE. The audio-password match considered care recipients only, so a caregiver signing in on their own phone was either nobody or, worse, the person they care for. The answer now names the role, and a caregiver is given a stable voice id on first use since the panel never needed one.
- `POST /api/voice/logout` and a new device state `logged_out`, deliberately distinct from `revoked`: a caregiver's refusal has to hold, but a person signing themselves out of a shared browser gets straight back in with their own password, no approval email, and the freed slot means switching roles cannot exhaust the cap of two.
- `GET /api/caregiver/context`: unread messages from her, when she last called, what is worth attention. Assembled from the same builders the panel and the digest use, so a caregiver cannot be told one story by email and another by voice.
- `POST /api/caregiver/announce`: a message spoken to her at her NEXT call, attributed to him.
- Both span EVERY family where that email is an active caregiver, not the single family row that happened to match the password. With more than one person in his care and no name given, the answer is the list of names and an instruction to ask which one: a message is never sent to a guess.
- `tests/role_switch_probe.py` (8 criteria) and `tests/callback_probe.py` in the nightly suite.

### Fixed
- Repaired a profile that testing on a shared browser had overwritten: the recipient's profile name had become the tester's, her real entries had been pushed out, and several fact documents plus stale blob copies carried his name. Rebuilt from the previous-version database, which none of it had touched. The one-off repair script is not part of this release; the device cap and the identity fixes are what prevent a repeat.

## [0.16.0] - 2026-07-22  (the approval link actually worked, and told the truth)

### Fixed
- EVERY approval email ever sent pointed at a 404. The link was built as `BASE_URL + /device/approve` while `BASE_URL` already ended in `/admin` and the routes were registered at the bare path. Found on the owner's first real use, an hour after the feature shipped. Routes now answer at both paths; the bare one stays as an alias for links already in inboxes.
- The link pointed at STAGING for a device seen on production, because `ADMIN_BASE_URL` is fixed. The voice fork now passes the host the call came in on, honoured only for whitelisted hosts (the rule the OAuth redirect already used).
- Every new approval request minted a new token, silently killing the link in the previous email -- the one a caregiver is most likely to open. A live, unspent token is reused instead.
- "This link has already been used. Nothing was changed" was shown to a caregiver who had just successfully approved a device. Consumed tokens keep their verdict (`token_used`, `token_outcome`), and both decision pages now report what actually happened, in either direction.

### Added
- A request to be called (`kind: callback`) gets its own subject and body, carries her own words, and states plainly that Lukas cannot connect the two of them, so nobody waits by a phone that will not ring (#2774 level 0).
- `tests/callback_probe.py` (wording) and three more criteria in `tests/device_auth_probe.py`: the emailed links resolve to real routes, they point at the host she called, a second email keeps the first link alive, and a second click reports the approval.

### Notes
- Nightly criteria suite: 46 passed, 0 failed, 0 phases crashed.
- The reuse check silently failed at first because the query selected two columns and the check referenced a third. The probe caught it before it reached anyone.

## [0.15.0] - 2026-07-21  (a caregiver's refusal holds)

### Fixed
- A device the caregiver REFUSED was handed back `trusted` the moment the audio phrase was spoken again: `resolve_access` re-trusted any existing row that was not `pending`. The refusal lasted one call and the whole approval step was decoration. A refused device now goes back to `pending` and asks again; only the caregiver can make it trusted.

### Added
- `device.refused_at`, stamped by both refusal paths (email link and panel revoke). The next approval email quotes the earlier refusal, so the caregiver knows they are being asked to reverse their own decision.
- `tests/device_auth_probe.py`: cap, pending, refusal-holds and approve-on-second-ask, against the live endpoint on a throwaway family with a unique nonsense phrase (the password match scans every recipient, so a plausible test phrase could bind probe devices to a real person).

### Housekeeping
- Grandfathered trusted devices on the migrated account reduced to the single device carried over from 1.0; the rest revoked. The affected rows were backed up inside the data volume before the change, outside git.
- `tests/criteria_voice.py` memory phase crashed on a missing `uuid` import, so its three criteria never ran while the suite still reported green.

## [0.13.0] - 2026-07-21  (admin sets recipient voice + model)

### Added
- Caregiver sets the recipient default VOICE and MODEL from the panel: person.voice_pref/model_pref; POST /admin/api/recipients/{id}/prefs (gated, whitelisted); GET /admin/api/choices; panel dropdowns. The voice fork applies them at session start (registry wins over client/db). Authoritative over the in-call set_voice.

## [0.12.0] - 2026-07-21  (deliver-at-next-call message + release notes)

### Added
- One-time message to a recipient at their NEXT session (memory queue subtype announce, max_shows 1). Caregiver: POST /admin/api/recipients/{id}/announce (gated) attributed by sender name; GET .../announces lists pending; panel has a Message-for-next-call field.
- Lazy release notes: voice enqueues a system announce once per RELEASE_NOTES version (profile marker notes_seen_version). Max 1-2 announces per call.

### Tests
- tests/smoke-etap5-announce.py D1 (1/1); D2/D3 live verified (queued -> delivered once -> not repeated).

## [0.11.0] - 2026-07-20  (consent + privacy, cat 11)

### Added
- Consent as a RECORDED voice disclosure (not a behavior gate): person gains consent_disclosed/at/text; POST /api/consent records the recipient spoken response (first-record-wins); exposed in recipient resolve + family detail + panel.
- Caregiver DELETE /admin/api/recipients/{id}/data -> crypto-erase the memory .db (gated). Panel shows the consent line + a Delete-all-data button.

### Tests
- tests/smoke-etap5-consent.py C1+C4 (4/4); C2 live disclosure+capture verified.

## [0.10.0] - 2026-07-20  (family message routing by name: inbox + email)

### Added
- POST /api/family/message {voice_uid,to,text} (internal): resolves the care recipient by voice_uid, finds the caregiver in HER family by NAME (fallback: all caregivers), stores a family-inbox mail row + emails each "New message from <recipient>" via Hestia SMTP + logs an event. Replaces the ops/Telegram hardcode for family messages -- deterministic, no Flint.
- Caregiver INBOX: GET /admin/api/inbox (unread count) + POST /admin/api/inbox/{id}/read; panel Inbox card with unread badge, click to mark read.
- registry.caregivers_in_family / store_family_message / inbox_for / mark_mail_read.

### Changed
- send_message tool now family-message semantics: to = the family member NAME the caller said (was business-domain routing to "ops"). Fork routes family messages through /api/family/message in registry mode; legacy path kept otherwise.

### Tests
- tests/smoke-etap5-famroute.py P1-P2 (3/3); P3 e2e verified. #2763 delegation regression green.

## [0.9.0] - 2026-07-20  (break-glass safety, cat 7)

### Added
- `POST /api/alerts/break-glass` (internal, called by the voice fork on a distress phrase): resolves the recipient by voice_uid -> urgent email to the family caregivers with the recipient name + cited utterance + time ("please check on X now", no diagnostic language) + logs a break_glass event. Unknown voice_uid -> no-op.
- registry.recipient_by_voice_uid / log_event.

### Tests
- tests/smoke-etap5-bg.py N2 (cp alert + event + unknown->0); N1 detector + N3/N4 e2e verified on the voice side.

## [0.8.0] - 2026-07-20  (Etap 5 runtime sub-B: "как там мама" + daily digest)

### Added
- Recipient status ("how is she"): `GET /admin/api/recipients/{id}/status` -> last call, calls in 7d, latest conversation summary, and acute "worth a look" items -- deterministic, from cp sessions + the recipient memory blob. Shown per recipient in the panel.
- Daily digest: `GET /admin/api/families/{id}/digest` (preview) + `POST .../digest/send` (email to the family's caregivers). Gentle framing, no diagnostic language (bench cat 9). Panel shows the digest + a "Send digest now" button.
- `send-digests.sh` + daily cron (01:00 UTC) -> admin.send_all_digests() for every family.
- registry.digest_recipients / all_families; memory.status_notes; admin generic _send_email.

### Tests
- tests/smoke-etap5-digest.py M1-M3 (3/3); M4 verified (real digest emailed to the owner).

## [0.7.0] - 2026-07-20  (Etap 5 runtime sub-A: session list on the dashboard)

### Added
- Caregiver dashboard "Recent calls": `GET /admin/api/recipients/{id}/sessions` (grouped from voice_turns by session_id: started/ended/turns/preview) and `GET /admin/api/sessions/{sid}/turns` (transcript), both authed + gated by family membership. Panel shows each recipient's recent calls, expandable to the transcript.
- registry helpers sessions_for / session_turns / session_family / recipient_voice_uid / family_of_recipient.

### Fixed
- The voice fork recorded sessions to cp only on the Authum remote-user path (absent on the Lukas web-mic path), so almost no calls were stored. Now every completed session records to cp under the recipient voice_uid.

### Tests
- tests/smoke-etap5-sessions.py L2-L3 (2/2); L1 verified by a real voice session (8 turns / 2 sessions under the recipient voice_uid).

## [0.6.0] - 2026-07-20  (Etap 5 sub-3: caregiver admin panel UI)

### Added
- Tailwind admin panel at /admin: create a family (bootstraps the signed-in caregiver as its admin), add care recipients with an audio password, see each recipient device + de-authorize, invite caregivers by email. Authed /admin/api/* endpoints gated by family membership (a caregiver only sees/manages families they belong to).
- registry helpers new_family / link_caregiver / add_recipient / caregiver_in_family / family_of_device / revoke_device_by_id / family_detail.

### Tests
- tests/smoke-etap5-panel.py K1-K5 (5/5, minted sessions); etap1 + etap3b + etap5-registry regression green.

## [0.5.0] - 2026-07-20  (Etap 5 sub-2: caregiver Google OAuth + admin panel + email invites)

### Added
- `admin.py`: caregiver web panel at `/admin` (traefik-routed on staging.lukas.example.org). Google OAuth authorization-code login (`/admin/auth/google` -> Google -> `/admin/auth/google/callback`); signed httponly+secure session cookie; `/admin/api/me`; `/admin/logout`. State+nonce CSRF; only the Google-verified email is trusted.
- Email invites: `POST /admin/api/families/{id}/invite` creates an invite and emails the accept link via Hestia SMTP (`info@lukas.example.org`); accepting while signing in binds the caregiver to the family.
- registry helpers `make_invite` / `bind_caregiver_by_invite` / `caregiver_context`.

### Config
- cp `.env` (gitignored) from secrets-cli: `LUKAS_GOOGLE_CLIENT_ID/SECRET`, `ADMIN_BASE_URL`, `ADMIN_SESSION_SECRET`, `SMTP_*`. requirements +httpx +itsdangerous. docker-compose env_file.

### Tests
- J1-J3, J6 green: traefik `/admin` route + cert; OAuth redirect params + CSRF cookie; `/admin/api/me` 401 unauth; no client_secret leak. SMTP send verified; full Google login is owner-manual.

## [0.4.0] - 2026-07-20  (Etap 5 sub-1: family registry)

### Added
- `registry.py` care-circle registry. Tables: family / person (is_care_recipient|is_caregiver, voice_uid, audio_password, google_email) / care_link (per-pair consent) / person_channel / device / invite.
- Endpoints: families + persons + channels + care-links CRUD; device trust (`GET /api/recipients/{id}/devices`, `POST /api/devices/{id}/revoke`); `POST /api/voice/resolve-access` = audio-password + device-fingerprint auth core (ledger P10: a trusted device needs no re-auth); invite tokens (`POST /api/families/{id}/invite`, `POST /api/onboarding/email`).
- Audio-password matching is LANGUAGE-NEUTRAL (Unicode letters/digits of any script -- works for a caller speaking any language).
- `resolve-identity` is now registry-backed (Python-side case-insensitive match for Cyrillic; legacy `people` table is fallback); voice-fork response shape unchanged.

### Tests
- `tests/smoke-etap5-registry.py` G1-G7 (7/7); etap1 + etap3b regression green.

## [0.3.0] - 2026-07-20  (Etap 3b: memory)

### Added
- `memory.py` memory adapter speaking the exact Mesh contract the voice fork calls
  (`GET /{guid}` -> `{content:<json {profile,queue}>}`, `PUT /doc/{guid}`), backed by
  one agent-memory `.db` per family under `/data/families` (crypto-erase = rm file).
- Typed facts: each queue fact with `fact_type` acute|chronic|preference is exploded
  into its own searchable agent-memory doc on PUT.
- `GET /api/memory/recall` runs agent-memory FTS (am#1/am#2 regression path).
- CareCall usage rules applied on GET: acute -> one next-call follow-up (armed once);
  chronic -> context only, never re-probed; abstention (only stored docs surfaced).
- `DELETE /api/memory/{guid}` crypto-erase (removes the family `.db` + wal/shm).
- agent-memory 0.2.1 binary bundled into the image; `families` guid->family map.

### Changed
- ops bridge pins the Flint executor to Google directly: `FLINT_PROVIDER=gemini`
  + `OPENROUTER_MODEL=gemini-3.1-flash-lite` (never OpenRouter, regardless of Flint
  global state). `FLINT_TOOL_ALLOWLIST=telegram_send` (least privilege).

## [0.2.0] - 2026-07-20  (Etap 2: executor)

### Added
- ops bridge (`bridge/ops_bridge.py`, systemd `lukas-ops-bridge.service`): polls cp
  mail for the executor, runs Flint headless, writes the reply back, posts
  tool.succeeded/failed events. OK:/FAIL: delivery-truth contract.
- `POST /api/messages/{id}/status` (new -> routed -> replied/failed).

## [0.1.0] - 2026-07-20  (Etap 1: control plane v0)

### Added
- Six endpoint shapes the voice fork consumes: persona `GET /api/agents/{slug}`,
  `GET /api/users/resolve-identity`, `POST /api/messages/send`,
  `GET /api/messages/inbox`, `GET/POST /api/events`, `POST /api/messages/record-voice`.
- SQLite (mail, events, voice_turns, people); personas/ (lukas core + body).
- Deterministic plane: no LLM decisions here, internal docker network only.
