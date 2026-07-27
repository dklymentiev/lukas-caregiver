# 07 — Operations

## Deployment shape

Two containers plus a reverse proxy. The voice service faces the browser and needs TLS, because
the microphone requires a secure context. The control plane should not be publicly reachable
except for the caregiver panel and the two device-approval routes, which arrive by email link.

```
internet -> reverse proxy (TLS) -> voice service   (8001)
                                -> control plane   (8030)  [panel + /device/approve|refuse only]
```

`deploy/` holds reference compose files from a real deployment behind Traefik. The root
`docker-compose.yml` is self-contained and meant for evaluation on a single host.

## First run

```bash
cp voice/.env.example voice/.env
cp control-plane/.env.example control-plane/.env
docker compose up -d --build
docker compose ps
curl -fsS localhost:8001/health && curl -fsS localhost:8030/health
```

Set before exposing anything:

| Variable | Why |
|---|---|
| `GEMINI_API_KEY` | The speech model. Nothing works without it. |
| `LUKAS_ADMIN_TOKEN` | Guards the diagnostic and memory routes. |
| `ADMIN_SESSION_SECRET` | Signs panel sessions. |
| `LUKAS_GOOGLE_CLIENT_ID` / `_SECRET` | Caregiver sign-in. |
| `SEED_ADMIN_EMAIL`, `SEED_ADMIN_NAME` | The first family admin. Leave empty to seed nothing. |
| `LUKAS_RETENTION_DAYS` | How long recorded speech is kept. Default 30. |
| `LUKAS_MESSAGE_RETENTION_DAYS` | How long delivered messages are kept. Defaults to the same window, for the same reason: she is told out loud that records last about a month, and a second number she was never told is a rule nobody can act on. A message she was never read is NEVER deleted by age -- an unread row is one she has not been told about, and deleting it on a timer destroys something she never received. |
| `LUKAS_MAX_TRUSTED_DEVICES` | Default 2. |

Leaving the example values in place is a security incident waiting to be filed. See `SECURITY.md`.

## Scheduled jobs

Four jobs. They are ordinary cron entries; nothing in the product schedules itself.

| Job | Suggested time | What it does |
|---|---|---|
| `control-plane/send-digests.sh` | 01:00 | Builds and sends the daily digest per family. |
| `control-plane/retention.sh` | 01:30 | Purges recorded speech past the retention window, and delivered messages past theirs. Reports both counts. |
| `control-plane/run-criteria-tests.sh <container>` | 04:15 | The 81-check suite. |
| your backup script | 03:00 | Encrypted archive of all three stores. |

**Write the logs somewhere the cron user can write.** This is not a hypothetical: these jobs
originally redirected into `/var/log/`, which the service user could not write. The shell failed
on the redirection and never executed the command, while cron dutifully logged the command line
every night. Syslog looked healthy for weeks and not one job had ever run.

Two habits follow from that:

1. Append an exit code to a status file, and check the status file rather than the schedule:
   ```
   0 1 * * * /path/send-digests.sh >> /path/logs/digest.log 2>&1; \
     RC=$?; echo "$(date -u -Is) digest exit=$RC" >> /path/logs/_status.log
   ```
2. Do not describe a scheduled job as an operating property of the system until the status file
   shows it has actually fired. "Runs nightly" is a claim about the past, not about crontab.

## Backups and restore

Back up all three stores: the voice service database, the family stores directory, and the control
plane database. Encrypt the archives. Keep a defined rotation window and know what it is, because
it bounds what "erased" means for your users.

**Run a restore drill on a schedule and log its verdict.** A backup nobody has restored is a
hypothesis. The drill should boot both services from the restored archive and assert that a
recipient's memory and sessions are present, then say so in one line that a human can grep for.

## Monitoring

Minimum viable, in order of what has actually bitten:

1. **Did the scheduled jobs run?** Alert on a missing line in `_status.log`, not on the crontab
   existing.
2. **Is a session two-way?** One-way audio was the single most distressing failure in production —
   she spoke into a void for up to two and a half minutes. The liveness watchdog handles it in the
   session; alert if it fires often.
3. **Connect success rate.** In the 1.0 deployment, 56% of sessions were failed or aborted
   connects. Track short-session rate as a first-class metric, not as a footnote.
4. **Container health.** Both services expose `/health`.
5. **API spend.** Per-family cost is small but it is the only recurring cost; a runaway loop is
   visible there first.

## Upgrades

- Deploy to a staging container first and run `make criteria` against it.
- If the change touched transport, sessions, turns, the prompt, tools, or an external API, run the
  full live benchmark before promoting. See `06-testing-strategy.md`.
- **Then actually promote it.** Measuring a behaviour on staging and describing it as the product's
  behaviour is a mistake worth naming: it is easy to run the benchmark on the release build, ship
  nothing, and forget that the real user is still on the old one. Check the running image digest,
  not the branch.
- If the disclosure wording changed, bump `LUKAS_CONSENT_VERSION` so every user is asked again on
  their next call.

## Incident notes worth keeping

| What happened | Lesson encoded in the code |
|---|---|
| Cron redirections into an unwritable path meant no job ever ran | Status file with exit codes; check the file |
| A crashed test phase was skipped while the suite reported green | The criteria suite fails the run on a crashed phase |
| A release note in one language dragged every reply into that language | Injected text is gated on the profile language |
| A deploy crashed on the caller's first utterance, hitting every user | Live benchmark gate before promoting |
| Audio went one-way with no detection | Liveness watchdog |

## Data requests

- **Export:** `control-plane/export-recipient.sh <recipient>` produces everything held about one
  person.
- **Erase:** unlinks that family's `.db`, `-wal` and `-shm`. Tell the requester plainly that
  encrypted backups persist until they age out of the rotation window; do not describe the erase
  as irreversible while a restorable archive exists.
