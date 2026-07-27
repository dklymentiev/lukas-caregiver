# voice — conversation service

Holds the live audio session with the speech model. Speech in, speech out.

It does **not** decide who the caller is, whether to alert anyone, or what to delete. Those are
control-plane operations. See `../docs/03-architecture.md`.

## Layout

```
backend/main.py    transport, session and turn handling, tool surface, prompt assembly
frontend/          the one-button page (plus PWA manifest and service worker)
bench/             evaluation harness
bench/evalsets/    the labelled sets every metric is scored against
tests/             probes and smoke tests
```

## Running it alone

Normally you bring up the whole stack from the repository root (`docker compose up -d --build`).
To run only this service, it still needs a reachable control plane at `SN_CORE_API_URL`.

```bash
cp .env.example .env      # at minimum GEMINI_API_KEY and LUKAS_ADMIN_TOKEN
docker compose -f ../docker-compose.yml up -d --build voice
curl -fsS localhost:8001/health
```

The microphone requires a secure context. `localhost` is fine; any other host needs HTTPS.

## The tool surface

The conversation model can call exactly these: `send_message`, `whats_new_with_her`,
`leave_message_for_her`, `ask_family_to_call`, `check_messages`, `set_voice`, `list_conversations`,
`end_call`.

Nothing there grants access, raises an alert, or deletes anything. If you add a tool, say in your
pull request why a persuasive sentence cannot abuse it.

## The benchmark

```bash
cd bench
python3 runner.py --ws ws://127.0.0.1:8001/ws    # plays 41 cycles in as real audio
python3 score.py                                 # recognition, latency, dead air, WER
python3 judge.py                                 # behavioural criteria
python3 report.py                                # readable exhibit
```

Runs land in `bench/results/<timestamp>/` and are rescoreable without replaying the audio. This
costs real API usage and takes around half an hour. Those directories are gitignored: a stored
run is a full transcript of a scripted session, and published alongside a real deployment it
reads as if it were a real conversation. Keep your runs local.

`bench/evalsets/` holds the labelled sets. They are documents rather than code on purpose: a label
inside a scoring script can be quietly bent until the number improves. Override their location
with `ALERT_DOC`, `CONN_DOC`, `LANG_DOC` if you keep yours elsewhere.
