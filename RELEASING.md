# Releasing

Versions are `MAJOR.MINOR.PATCH` with `-rcN` for release candidates. `voice/VERSION` and
`control-plane/VERSION` are versioned independently; the product version is the voice service's.

## Checklist

1. **Fast gate.** `make criteria` — must be `0 phases crashed`, and no failure other than the three
   standing ones named in `docs/06-testing-strategy.md` (`A1-cp`, `C3a-voice`, `C5`: the missing
   session tag and the two deletion checks that depend on it). Current baseline is
   `138 passed, 0 failed, 9 not automated` (1.2.1). The three failures named below as standing
   -- `A1-cp`, `C3a-voice`, `C5` -- now pass; keep reading the number the suite prints rather than
   this line. A crashed phase fails the run; do not read past it.

   Do not carry a number forward from this file into a published document without re-running.
   `81 passed, 0 failed` sat here through a release in which four of the probes the script invoked
   were not in the repository at all, so the gate could not run from a clean clone and the figure
   described a suite nobody could reproduce.

2. **Live benchmark gate.** Required if the change touched the websocket transport, session or
   turn handling, the system prompt, tool definitions, or an external API call.
   ```bash
   make bench
   ```
   Real model, real audio, one consecutive pass. Compare against the previous run directory.
   Investigate any drop in lines-transcribed-exactly, any p95 above 2 s, any dead-air occurrence,
   and any criterion that flipped from met to not met.

3. **Behaviour evals** if the prompt or the relevant behaviour changed:
   ```bash
   make alert-eval lang-eval connection-eval
   ```
   If a prompt was revised with the evaluation criteria in view, label the resulting figure as
   measuring the revised prompt. Do not present it as an untouched measurement. See
   `CONTRIBUTING.md`.

4. **Changelog.** Write the entry for someone who was not there: what broke, for whom, and what
   happens now instead. Name the run directory behind any figure you quote.

5. **Bump** the `VERSION` file of whichever component changed.

6. **Tag** `v<version>` and note the benchmark run directory in the tag message.

7. **Deploy to staging**, re-run `make criteria` against the staging container.

8. **Promote to production, and verify the running image.** Compare the digest of the file inside
   the running container with the release, not the branch name. It is easy to benchmark a release
   build and ship nothing.

9. **If the disclosure wording changed**, bump `LUKAS_CONSENT_VERSION` so every user is re-asked
   on their next call.

10. **After the first scheduled night**, check `_status.log` for the digest, retention and criteria
    exit codes. A schedule is not a fact until it has fired.

## What blocks a release

- Any failing check in the criteria suite.
- A crashed phase, even if everything else passed.
- A live benchmark that was not run when the gate required it.
- A metric quoted in the changelog without a stored run behind it.
- A prompt tuned against an evaluation set and reported as an untouched measurement.
