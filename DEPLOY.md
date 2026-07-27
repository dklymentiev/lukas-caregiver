# Deploying to production

The person on the other end is an older adult who cannot see the screen. She cannot read an
error, cannot be walked through a reinstall, and will not report a fault: she will simply stop
calling. That is what this procedure is written against.

Two rules order everything below.

**Her memory must survive the deploy.** It is the only thing that cannot be re-created. Facts she
told the companion, her conversations, her family's messages: all of it lives in stores that a
careless deploy can drop. Back up first, verify the backup, then deploy.

**Access may break, and that is recoverable.** If her device loses its credential, a caregiver
issues a setup link and she is back. Annoying, not fatal. Never trade a risk to the memory for a
convenience in the access path.

`RELEASING.md` covers cutting a release: gates, changelog, version, tag. This file covers putting
one on the machine people use.

---

## 1. Know what you are moving

```bash
docker ps --format '{{.Names}}\t{{.Status}}'
docker exec <voice-container> sh -lc 'wc -l /app/backend/main.py'   # what is actually running
docker inspect <cp-container> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'
```

Write down the two container names, the volume paths, and the line count or image digest of the
build being replaced. You will need them for the rollback, and a rollback is not the moment to be
looking them up.

The control plane owns the data. The voice service owns the call. They upgrade in that order.

## 2. Back up, and prove the backup

Every store, before anything is stopped:

```bash
# control plane: registry, messages, events, and one memory .db per family
docker exec <cp-container> sh -lc 'sqlite3 /data/cp.db ".backup /data/cp-backup.db"'
docker cp <cp-container>:/data /backup/lukas-<date>/cp-data

# voice service: sessions, turns, transcripts
docker cp <voice-container>:/data /backup/lukas-<date>/voice-data
```

Then prove it, because a backup nobody has restored is a hypothesis:

```bash
sqlite3 /backup/lukas-<date>/cp-data/cp-backup.db 'pragma integrity_check;'
sqlite3 /backup/lukas-<date>/cp-data/cp-backup.db 'select count(*) from person;'
ls /backup/lukas-<date>/cp-data/families/*.db | wc -l
```

Record the person count and the family-file count. After the deploy they must match.

## 3. Gates, on staging, against the build you are about to ship

```bash
make criteria VOICE_CONTAINER=<staging-voice> CP_CONTAINER=<staging-cp>
```

Zero crashed phases, and no failure other than the standing ones named in
`docs/06-testing-strategy.md`. A crashed phase fails the run; do not read past it.

If the change touched transport, sessions, turns, the prompt, tools, or an external API:

```bash
make bench
```

Compare with the previous run directory: lines transcribed exactly, p95 under two seconds, dead
air, and any criterion that flipped from met to not met.

Take the numbers the suite prints. Do not carry a count forward from a document.

## 4. Environment, checked once per deploy

| Variable | Set it to | Why it matters |
|---|---|---|
| `ENV_LABEL` | `prod` | Hides the audition picker and turns off the on-screen debug log. It is substituted into the page at image build time, so it is a build argument, not a runtime one. |
| `LEGACY_ENROLL_CUTOFF` | an ISO timestamp a day or two out, **only** for a deploy that changes the access model | Opens the one-time conversion of existing devices. Empty means closed. Leaving it open leaves an unauthenticated route that mints an identity. |
| `LUKAS_CONSENT_VERSION` | bump it only if the disclosure wording changed | Everyone is asked again on their next call. Bumping it for no reason spends her patience. |
| `GEMINI_MODEL` | the default brain | The caregiver's per-person `model_pref` wins over this. There is no model choice on her page, by design. |

## 5. Cutover

Control plane first:

```bash
cd control-plane && docker compose up -d --build
docker exec <cp-container> sh -lc 'sqlite3 /data/cp.db "pragma table_info(device);"' | grep secret_hash
docker exec <cp-container> sh -lc 'sqlite3 /data/cp.db "select count(*) from person;"'
ls /var/lib/docker/volumes/<cp-volume>/_data/families/*.db | wc -l
curl -fsS http://127.0.0.1:<cp-port>/health
```

The schema migrates itself: missing columns are added, indexes are created, nothing is dropped.
That is also why a rollback of the code does not need a rollback of the database. The person count
and the family-file count must equal what you recorded in step 2. If either dropped, stop and
restore; do not "look into it while it runs".

Voice service second:

```bash
cd voice && docker compose -f docker-compose.prod.yml up -d --build
curl -fsS https://<host>/ | grep -c '__ENV_LABEL__'   # must be 0: the placeholder was substituted
curl -fsS https://<host>/ | grep -c 'id="modelSel"'    # must be 0: no model choice on her page
curl -fsS https://<host>/ | grep -o 'IS_PROD = ("[a-z]*"' # must read "prod"
```

That first check has a history: the gate is a string substitution, so a build that forgets it
leaves the debug panel and the picker live on the page she uses, and nothing else complains.

## 6. Prove it works before you believe it

1. **A stranger stays out.** Open the site in a fresh browser profile. It must not reach a
   conversation. If an unenrolled device gets in, stop and roll back.
2. **Her device converts.** After a deploy that changed the access model, watch for her next call:
   ```bash
   docker logs -f <voice-container> | grep -i 'legacy device .* migrated'
   docker exec <cp-container> sh -lc \
     "sqlite3 /data/cp.db \"select id, status, secret_hash is not null from device where recipient_id=<id>;\""
   ```
   The row that was trusted with a fingerprint should now hold a secret and an empty fingerprint.
3. **She was heard.** One real conversation, end to end, with a reply in her language, and a turn
   written to the store:
   ```bash
   docker exec <cp-container> sh -lc "sqlite3 /data/cp.db 'select count(*) from voice_turns;'"
   ```
4. **Her facts are still there.** Ask the panel for her profile, or read the family file. A deploy
   that keeps the sessions and loses the typed facts looks fine from the logs and is a failure.

## 7. Rollback

Repoint the reverse proxy at the previous container, which is why the old one stays up and
unrouted rather than being removed:

```bash
cp /server/traefik/config/custom/lukas.yml.bak-<version> /server/traefik/config/custom/lukas.yml
```

The database needs no rollback for an additive migration. If a data check in step 5 failed, stop
the new containers first, restore from `/backup/lukas-<date>/`, and only then bring the old build
back up.

## 8. Close up

- Unset `LEGACY_ENROLL_CUTOFF` once her device has converted. The window is for an afternoon, not
  for a quarter.
- Revoke devices that are trusted but unused: the cap is two, and a stale row can crowd out the
  device she actually holds.
- Write the changelog entry for someone who was not there: what broke, for whom, and what happens
  now instead.
- Note the deploy in the operations log with the image digest, not the branch name. It is easy to
  benchmark a release, ship nothing, and forget that the real user is still on the old build.

## Failures this procedure exists to prevent

| What happened | What in here catches it |
|---|---|
| A deploy crashed on the caller's first utterance, hitting every user | Bench gate before promoting, stranger check after |
| `81 passed, 0 failed` was quoted from a document while four probes were not in the tree | Take the number the suite prints, on this build |
| A crashed test phase was skipped while the suite reported green | Zero crashed phases, or the deploy does not happen |
| An erase reported success and left the verbatim turns behind | Data checks read the stores, not the return code |
| Cron redirections into an unwritable path meant no job ever ran | Check the status file, not the crontab |
| A release note in one language dragged every reply into that language | Injected text is gated on the profile language; re-read it before shipping |
