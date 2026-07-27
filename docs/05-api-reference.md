# 05 — API Reference

Two services. The voice service is what the browser talks to; the control plane is what the voice
service and the caregiver panel talk to.

Every control-plane route is classified in code as one of three kinds, and a route that is not
classified is refused rather than guessed about:

- **public** — health, the OAuth dance, the emailed decision pages, and enrollment. Enrollment is
  public because the one-time link *is* the credential; the browser opening it has nothing else to
  present, which is the point of enrolling.
- **session** — a caregiver signed in to the panel, further narrowed per route to the families
  they belong to.
- **service** — the voice service, presenting `LUKAS_SERVICE_TOKEN` in `X-Lukas-Service`.

Keeping the control plane off the public internet is still advised, but it is no longer the thing
that makes this safe. Interactive docs and the OpenAPI schema are not served.

## Voice service (default port 8001)

### Websocket

| Route | Purpose |
|---|---|
| `WS /ws` | The conversation. Browser sends microphone audio frames and control messages; server streams audio and events back. |
| `WS /ws-brain` | Diagnostic channel for a text-only session. |

### HTTP

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/health` | Liveness. |
| `GET` | `/` | The one-button page. |
| `GET` | `/debug` | Diagnostic page. Requires the admin token, and is not reachable under `/static`. |
| `GET` | `/enroll/{token}` | Spend a one-time setup link: mints the device credential and sets it in an HttpOnly cookie. Every failure renders the same page. |
| `POST` | `/api/device/migrate` | One-time conversion of a device trusted under the pre-credential scheme. |
| `GET` | `/manifest.json`, `/sw.js` | PWA assets, so the page can be added to a home screen. |
| `POST` | `/api/register` | Register a browser as a device for a recipient. |
| `POST` | `/api/update-profile` | Update per-person settings (language, voice). |
| `GET` | `/api/debug` | Runtime state for diagnostics. Admin token. |
| `GET` | `/api/logs/{session_id}` | Turn log for one session. Admin token. |
| `GET` | `/api/memory/{uid}` | Read the typed memory for a user. Admin token. |
| `POST` | `/api/memory/{uid}/notify` | Push a fact or announcement into a user's memory. Admin token. |

Admin-token routes read `LUKAS_ADMIN_TOKEN`. Set it to a real random value.

### Conversation model tool surface

This is the complete list. It is short on purpose: nothing here grants access, raises an alert, or
deletes anything.

| Tool | Effect |
|---|---|
| `send_message` | Pass a message from her to a caregiver. |
| `whats_new_with_her` | Retrieve what the family has been told recently. |
| `leave_message_for_her` | Caregiver-to-recipient message retrieval. |
| `ask_family_to_call` | Ask a family member to call her. |
| `check_messages` | Check for waiting messages. |
| `set_voice` | Change the voice mid-conversation. |
| `list_conversations` | Read back her conversations, numbered. |
| `end_call` | End the session. |

Deletion is requested by voice but executed by the control plane; the model does not hold the
operation.

## Control plane (default port 8030)

### Service

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/health` | Liveness. |
| `GET` | `/api/agents/{slug}` | Persona for the voice front. `?body=true` returns the full body. 404 keeps the voice fail-soft path honest. |

### Identity and access

| Method | Route | Purpose |
|---|---|---|
| Method | Route | Kind | Purpose |
|---|---|---|---|
| `POST` | `/api/devices/enroll` | public | Spend a setup link; returns the device credential once. |
| `POST` | `/api/devices/migrate` | public | Convert a pre-credential device, once. |
| `POST` | `/api/voice/resolve-device` | service | Who is on this device. Returns nothing for an unknown credential, and records nothing. |
| `POST` | `/api/devices/rotate` | service | Issue a fresh credential; the previous one stays valid for a short grace window. |
| `POST` | `/api/devices/logout` | service | Sign out, which destroys the credential. Requires the device's own. |
| `POST` | `/api/devices/request-approval` | service | Anomaly notice to the caregiver who enrolled the device. |
| `GET` | `/device/approve`, `/device/refuse` | public | Confirmation page for an emailed decision. Changes nothing. |
| `POST` | `/device/approve`, `/device/refuse` | public | The decision itself, from that page. Single-use token, 48-hour TTL, recorded verdict. |
| `POST` | `/admin/api/persons/{pid}/enroll-link` | session | Issue a one-time setup link. Shown once, never sent by this service. |
| `GET` | `/admin/api/persons/{pid}/devices` | session | Devices, with who enrolled each. No credential or fingerprint is returned. |
| `POST` | `/admin/api/devices/{device_id}/revoke` | session | Remove a device. |

`GET /api/users/resolve-identity` still exists as a service route for name lookup. It no longer
takes part in deciding who is calling.

Removed, and not replaced: `GET /api/recipients/{id}/devices`, which returned the device
fingerprint unauthenticated — and under the old scheme that value was the credential;
`POST /api/voice/logout`, which took a bare fingerprint and could sign out anybody's phone; and
`POST /api/devices/{id}/revoke`, which let anyone lock her out.

### Memory and events

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/events` | Voice service posts turns, access events, alerts. |
| `GET` | `/api/events` | Read events. |
| `POST` | `/api/messages/send` | Message from recipient to family. |
| `GET` | `/api/messages/inbox` | Waiting messages. |
| `POST` | `/api/messages/{mid}/status` | Mark delivered / read. |
| `POST` | `/api/messages/record-voice` | Record a spoken message. |
| `POST` | `/api/consent` | Record that the disclosure was given, with its version. |
| `POST` | `/api/person/notes-seen` | Mark release notes as seen for a person. |

Memory read, write, export and erase are served by the memory router; erase unlinks the family
`.db`, `-wal` and `-shm`.

### Alerts

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/alerts/break-glass` | The out-of-band judge raises an emergency; the control plane emails the caregiver with the quoted utterance and a timestamp. |

### Caregiver panel

Google sign-in at `/admin/auth/google`; session cookie signed with `ADMIN_SESSION_SECRET`.

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/admin` | The panel. |
| `GET` | `/admin/api/me` | Current caregiver. |
| `POST` | `/admin/api/families` | Create a family. |
| `GET` | `/admin/api/families/{fid}` | Family detail. |
| `POST` | `/admin/api/families/{fid}/recipients` | Add a recipient. |
| `POST` | `/admin/api/families/{family_id}/invite` | Invite a caregiver. |
| `GET` | `/admin/api/families/{fid}/digest` | Render today's digest without sending. |
| `POST` | `/admin/api/families/{fid}/digest/send` | Send it. |
| `GET` | `/admin/api/recipients/{rid}/status` | Status line for a recipient. |
| `GET` | `/admin/api/recipients/{rid}/sessions` | Her conversations. |
| `GET` | `/admin/api/sessions/{sid}/turns` | Turns of one conversation. |
| `POST` | `/admin/api/recipients/{rid}/prefs` | Language, voice, model, reminder rules. |
| `GET` | `/admin/api/choices` | Available languages, voices, models. |
| `POST` | `/admin/api/recipients/{rid}/announce` | Queue something for the companion to tell her. |
| `GET` | `/admin/api/recipients/{rid}/announces` | What is queued. |
| `GET` | `/admin/api/inbox` | Messages from her. |
| `POST` | `/admin/api/inbox/{mail_id}/read` | Mark read. |

## Command line

| Command | Purpose |
|---|---|
| `control-plane/export-recipient.sh` | Export everything held about one recipient. |
| `control-plane/retention.sh` | Purge recorded speech past the retention window. |
| `control-plane/send-digests.sh` | Build and send the daily digests. |
| `control-plane/run-criteria-tests.sh <container>` | The shared criteria suite. |
| `control-plane/tests/enroll_probe.py`, `voice/tests/enroll_ws_probe.py` | Device-credential criteria (DE1–DE35). |
| `control-plane/tests/cpauth_probe.py` | Control-plane authentication criteria (CP1–CP12). |
| `voice/bench/runner.py`, `score.py`, `judge.py`, `report.py` | Benchmark: play, score, judge, render. |
| `voice/bench/alert_eval.py`, `lang_eval.py`, `connection_eval.py` | Evaluations against the labelled sets. |
