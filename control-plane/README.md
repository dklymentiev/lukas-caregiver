# control-plane — the decisions our code owns

Identity, device trust, memory, the digest schedule, the family alert, and deletion. This exists so
that a language model is not in the path for access, safety, or deletion.

See `../docs/03-architecture.md`.

## Layout

```
app.py                 service entry, schema, first-admin seed, router mounting
registry.py            identity resolution, device trust, approval tokens
memory.py              per-family store, typed facts, export, erase
admin.py               caregiver panel, digests, alert delivery, device approval
personas/              the system prompt, split into core and body
tests/                 the criteria suite
retention.sh           purge recorded speech past the retention window
send-digests.sh        build and send the daily digests
export-recipient.sh    export everything held about one recipient
run-criteria-tests.sh  the criteria suite
purge_1_0.py           one-time purge helper for a legacy 1.0 store
```

## Running it

```bash
cp .env.example .env
# at minimum ADMIN_SESSION_SECRET, ADMIN_BASE_URL, and the Google client pair
docker compose -f ../docker-compose.yml up -d --build control-plane
curl -fsS localhost:8030/health
```

`ADMIN_BASE_URL` must be the address a caregiver can actually reach: it is what device-approval
links are built from, and those arrive by email.

## Memory model

One SQLite file per family under `FAMILIES_DIR`. Erasing a family unlinks the `.db`, the `-wal` and
the `-shm` — that is the whole operation.

Facts are typed, and the type is the behaviour:

| Type | Behaviour |
|---|---|
| acute | returned to once on the next call, then retired |
| chronic | kept as context, not re-asked |
| preference | applied silently |

Extraction from a finished conversation is done by a model. `do_not_store` is enforced
deterministically at write time, outside the model, in both services.

## Access policy

Her own device is recognised without a password. Beyond `LUKAS_MAX_TRUSTED_DEVICES` (default 2), a
further device waits for a caregiver to approve it by email. The email names the device type, the
city and the time. Links are single-use with a 48-hour expiry and carry their own recorded verdict:
a second click reports the outcome rather than re-deciding.

The identity phrase is matched here, server-side, by fuzzy comparison. Two people in a household
sharing a first name resolve to `ambiguous`, never to a guess.

## The criteria suite

```bash
bash run-criteria-tests.sh <voice-container-name>
```

The criteria suite runs across both services. It fails the run on a crashed phase — that rule exists
because a crashed phase was once silently skipped while the suite still reported green. This is the
gate to run before every pull request.

## Scheduled jobs

`send-digests.sh`, `retention.sh` and `run-criteria-tests.sh` are ordinary cron entries; nothing
here schedules itself. Write their logs somewhere the cron user can write, append an exit code to a
status file, and check the status file rather than the crontab. See `../docs/07-operations.md` for
why that warning is specific rather than generic.
