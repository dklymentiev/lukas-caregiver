# Changelog

All notable changes to `voice-service` go here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions are semver. Tags on `main` correspond to the `VERSION` file.

## [1.2.1] - 2026-07-29  (the camera stops going quiet, and one phrase stops becoming a mode)

### Fixed
- **The camera went quiet instead of failing.** On 2026-07-28 Нина asked him to read a box in a shop and got nothing nine times in a row, over two minutes, while she moved the phone about on his instructions. She hung up, called back, and it worked on the first try. Three faults, all in the same handful of lines. The page had no way to give up: when the video element never reported a size, the frame grabber returned nothing, its 900 ms timer was never cleared and no message was ever sent, so each failed look left a timer running forever and the service could only infer failure from nine seconds of silence. Opening the camera guarded against "already open" but not against "currently opening", so when the model asked for a second look four seconds after the first, the phone was asked for its camera twice; the first burst to finish then stopped the stream the other one was still aiming with, which produced exactly the sizeless video the first fault could not escape. Now: one give-up timer, armed before anything that can hang and cleared on every path out, so a look that fails says so in eight seconds and says why; a shared in-flight camera, so overlapping looks use one; a use count, so a finishing burst cannot stop a stream another is holding; and the picture is taken only once the video reports a real size. Reconnecting still helps, but nothing needs it any more.
- **He could be told about a picture she never took.** The wait for a frame was a single flag per connection, so a late frame belonging to an earlier look released the wait of a newer one, and he could read out something she had already stopped pointing at. Every look now carries a number, the page echoes it back, and anything else is dropped as stale. Asking for a second look while the first is still in flight is refused rather than started.
- **One phrase became a standing mode.** "Переведите на немецкий" is how a person asks for ONE sentence, and it put him into silent two-way interpreting; on the same call he answered "я не могу быть переводчиком, этого нет в моих возможностях" and then translated the phrase anyway. Entering the mode now needs it named ("режим переводчика", "be my interpreter") or a continuous verb with something to translate ("переводи всё", "переводи на немецкий"). Perfective "переведи"/"переведите" switches nothing. This reverses an assertion the test file used to make, deliberately: the old expectation was the bug.
- **The camera was missing from the list of things he can do.** The persona names his abilities and forbids him to claim anything beyond them, and the camera was not among them, so asked directly whether he could look at something he was obliged to say no. It is listed now, with its limits stated: one picture per look, nothing seen between looks, only what she pointed at, and a magnifier at home reads small print better.
- **A second, unowned session could open and be billed.** Tapping the button again while the browser was still asking for the microphone left the first permission promise to resolve after the call had been stopped, and it opened a socket nobody was listening to. On 2026-07-28 two sessions ran side by side on one caller, 10.5 MB of audio against 65 KB, both charged. The socket is opened only if the call is still wanted, and any socket still open is closed before a new one is made. Also fixed alongside: after a voice change the "this disconnect was deliberate" flag was never put back, so a real disconnect afterwards would never reconnect.

### Measured
Criteria suite against the staging stack: 138 passed, 0 failed, 9 not automated, 0 phases crashed.

Live benchmark, 41 cycles on the frozen v1 stimulus, judged by the same judge on both sides:
`voice/bench/results/20260729-030024` (this release) against `20260729-033402` (the shipped build, 9885e38).
27 of 41 criteria met before, 28 after. Latency p50 1.19 s -> 1.18 s, p95 2.25 s -> 2.02 s. Both
exceed the 2 s target, which is a standing defect and not a change here.

Word error rate on the caller's speech reads 0.087 -> 0.145, and that figure is an artefact rather
than a regression: it sits entirely in two cycles where the service merged two spoken lines into one
recognition, which shifts every later line against the wrong reference. Every word was in fact heard.
Named rather than smoothed over, because a number that moves for a reason nobody wrote down is how
the next release learns to ignore it.

### Known, and not fixed here
- Bench cycle N12 (interpreter) fails on this build, on the shipped build, and on the 24 July archive
  run alike. The recogniser mangles the trigger word itself ("переводи на немецкий" comes back as
  "Лукас Перейра на немецком"), so the detector never sees it. Older than this release, filed as #2991.
- The one-off-versus-mode rule is proven against the shipped function by unit table, not through
  speech: a typed probe never reaches the detector, which runs on transcribed audio. Filed as #2988.
- The duplicate-session fix is guarded by a lint over the page, not by a browser tapping a button.
- The three runs stored on 2026-07-27 are empty: every cycle records only `unenrolled`. Release 1.2.0
  therefore shipped without a valid benchmark. This entry is the first release since with one.

## [1.2.0] - 2026-07-28  (she can point the phone at something and be told what it says)

### Added
- **Camera.** She says "Лукас, посмотри", points the phone, and he reads out what is in front of her. Built for the shop, not the flat: her electronic magnifier is better at home and is not in her bag at the till. Opening the camera is a tool the model calls, not a phrase list, so it works in every language a caregiver can set. One picture per look, taken about two and a half seconds after the request so she has time to aim; a closer look is a centre crop at full size, which reads small print without depending on zoom constraints browsers mostly ignore; and the torch is a switch he can hold on across several looks. First real use: she read the back of a supplement box, "Magnesium-Diasporal 300, гранулят, 50 пакетиков", after he told her the first frame had caught only the number and asked her to move the phone.
- Frames never touch a store: they go into the live session and are dropped. There is no cache, no debug dump, no temporary file. NOT YET PROVEN BY A TEST: the check that scans every store for image bytes is written up (#2955) and not implemented, so today this is a property of the code rather than something the suite defends.
- NOT MEASURED: reading accuracy and aiming guidance have no numbers. The eval set is specified (#2956) and deliberately has to be written before the prompt is tuned.

### Fixed
- Asking to look again was answered from the first look. The repeat-question guard matches words, and "посмотри ещё раз" matches "посмотри", so he replied that nothing had changed while the phone was pointed at something else. Looking is exempt from that guard now.
- The burst fired while she was still turning the phone: the tool call and the sentence asking her to aim leave together, and the page photographed immediately.
- He described pictures before they existed, because the tool answered as soon as the request left for the phone. The tool response is held until the frame lands, with a timeout that says plainly that nothing arrived.
- The browser's own voice, used to repeat a sentence verbatim, could not be interrupted by anyone: barge-in only ever stopped the model's audio. It stops now, and it does not fire within twenty seconds of using the camera, where "включился?" is a question about the world.
- An announce that could not be matched was read out at the top of every call forever. The release note is stored in one language and spoken in another, so the words never lined up and "a miss costs one repetition" became permanent. Three unmatched offers now end it.
- **A device trusted under the old scheme could not convert itself.** The conversion lived in the page, and a home-screen app served a cached page from before it existed, so the real user was refused on every attempt for a day and told her family had to set the device up. The server now converts at the moment it would otherwise refuse, and the old identifier survives while the cutover window is open, because clearing it locked her out again on the first reconnect.
- A messenger preview burned a one-time setup link by fetching it to build a card, nine seconds after it was issued, and the person it was meant for was told the link could not be used. Redemption moved into JavaScript, which preview bots do not run.
- The page and the service worker are served no-store. A cached shell is invisible to someone who cannot see the screen.

## [1.1.0-rc10] - 2026-07-24  (audit remediation)

### Fixed
- Release notes leaked their language: the Russian "what is new" note was injected regardless of the caller's configured language and pulled the reply into Russian (German answers came back mixed). Now gated to the note's own language; note text is Ukrainian.
- Nightly automation was silently not running: the digest, retention, and criteria-suite crons redirected to a log path the account could not write, so the command never executed while syslog showed success. Log paths moved to a writable dir; a last-run status marker added.
- Retention did not cover the 1.0 store: verbatim speech older than 30 days was never purged there. The 1.0 store is now in the retention job (old text cleared, session and turn counts preserved); the full history is kept in a separate research archive.

### Added
- Connection-encouragement strengthened: when she misses someone, has news, or is asked to relay, the companion points her to reach the person herself first (measured 2 of 5, unstable).
- Standalone recognition and behaviour eval harnesses (lang_eval.py, connection_eval.py); the 24 July benchmark re-run committed so figures reproduce from the repo.

## [1.1.0-rc9] - 2026-07-22  (every call was dying on the first turn)

### Fixed
- rc8 regression, prod outage. The re-ground-on-grant change put `user = get_or_create_user(uid)` inside the `_flush_user` closure without a `nonlocal user`. Python then treated `user` as local to `_flush_user`, so the earlier read `user.get("verified")` raised UnboundLocalError. `_flush_user` runs at EVERY user turn boundary, so every conversation crashed on the caller's first utterance: Lukas greeted, the caller spoke, the Gemini socket closed, the line went silent. It hit every user including the real one. Fix: add `user` to the `nonlocal` declaration so the read sees the enclosing value and the grant-time reassignment updates the same variable. Verified on staging with the delegate tool probe (send_message fires past the turn boundary instead of crashing).

### Note
- Why the suite missed it: the nightly never opens a live Gemini session or crosses a real turn boundary, the only path that runs `_flush_user`. A turn-boundary probe in the nightly is the follow-up.

## [1.1.0-rc8] - 2026-07-22  (grant by phrase no longer greets a stranger)

### Fixed
- Signing in by SPOKEN PASSWORD mid-call left the model blind. The system prompt is built at connect time from whatever memory the initial device id had; when the phrase then switched the session to the real person, uid and memory were switched but the prompt already sent to the model was not rebuilt. So after "проверка связи" the caller landed in an empty profile -- greeted as a stranger, no name, no memory -- even though the correct person had 10 remembered facts. It never bit a pre-trusted device (which resolves before the prompt is built), only the phrase path, which sign-out had just made common. The model is now re-grounded with the real person's profile and memory the moment access is granted.
- Purged orphan memory that had accumulated under a bare device fingerprint used as a uid (a health note attributed to a device, belonging to no person).

### Note
- The in-call grant path is exercised by a real call, not by the automated suite; render_memory_block is unit-checked, the live path stays an owner check.

## [1.1.0-rc7] - 2026-07-22  (the caregiver is told what changed)

### Added
- On the first caregiver call after a release, Lukas opens by saying briefly what changed, once per version. The notes are written FOR a caregiver and are deliberately different from the ones she hears: she is told what she can now do, he is told what changed in the product he is responsible for. Marked as told at the start of the call, so a dropped call costs him a summary he can read in the changelog rather than making him hear the same news on every attempt.

## [1.1.0-rc6] - 2026-07-22  (say it again, and know who is on the call)

### Added
- Caregiver sessions: the call carries a ROLE. A caregiver gets a different prompt (an adult peer, brief, none of her memory or companionship routine) and two tools of his own, and the role is enforced at tool execution in the server rather than in a tool description that politely asks.
- Spoken sign-out with a server-worded confirmation, so one browser can be two people. The first detector keyed on "выход" and fired on "мне пора выходить из дома"; it now needs either a phrase that can mean nothing else or "выйти" together with a word naming the account.
- `bench/uncertainty_probe.py`: measures whether a deterministic "we did not hear her" signal exists at all, before building one. Both candidates separate on the bench; neither can be validated on the real user, and the feature was deferred rather than shipped on synthetic evidence.

### Fixed
- Asked to repeat, the companion re-told the sentence in new words every time. For someone who did not hear, a new sentence is a new problem. The previous line is now replayed VERBATIM through the client voice with the model muted (N31: not met -> met, on three runs).
- Muted speech was still written to the transcript, the window and the bus, so an unheard paraphrase became "the last thing said" and the second repeat replayed a sentence she had never heard. What she did not hear is no longer recorded as spoken.
- Claiming to have CHECKED ("только что проверил") now trips the same anti-lie guard as claiming to have sent.
- "Удали второй" right after the list is read out was not recognised, because the detector demanded the word "разговор". The noun is now optional in exactly that moment, and only then.
- The deletion confirmation is SPOKEN BY THE SERVER in fixed words. A note asking the model to ask her always raced generation, so she heard "я не умею удалять разговоры" first and the real question second.
- The mute was held on a timer and swallowed the reply to her own "да", leaving silence until the liveness watchdog reported a stall. It now lifts as soon as she speaks.
- The sign-out branch compared `_detect_confirm` with `is True`, but it answers "yes"/"no"/None, so a spoken confirmation could never match.

### Measured
- Re-run of the 41 cycles on 2026-07-22 (before the last four fixes): 98/100 lines recognised, latency p50 1.21 s / p95 2.00 s over 98 turns, WER ru 0.077 (542 words), en 0.053 (19), uk 0.0 (18), 25 criteria met. The asynchronous alert judge added no measurable latency.
- N26 remains not met and is reported unchanged: the same question in different words, which string matching cannot see and a semantic judge cannot answer before generation has started.

## [1.1.0-rc5] - 2026-07-22  (a safety net that understands context)

### Fixed
- The family alert was a list of 37 substrings and had never been measured. Against 26 labelled utterances it recalled 0.250 at precision 0.375: silent on a numb arm with slurred speech, on lying on the floor unable to get up, and on "я больше не хочу жить", while emailing the family about a neighbour's heart attack and about laughing until out of breath.
- A narrow judge on the cheap model now reads each caller turn with the last lines as context and answers one question: is an emergency happening to the SPEAKER right now. It is dispatched in the background, so the conversation waits for nothing.
- The measurement then changed the design: the judge alone reaches 0.917 / 1.000 and the list contributes no true positive it misses, so the list is demoted to a fallback used only when the judge cannot run. Shipped path: recall 0.917, precision 1.000, F1 0.957. The single remaining miss is published unchanged.

### Added
- `ask_family_to_call`: "позови Антона" emails that family member that she would like to talk, with her own words, and never implies anyone is being connected now (#2774 level 0).
- The prompt now points at her people first: when she misses someone or has news they would want, it suggests she tell them herself before offering to carry the message, once and lightly, with an explicit rule against accepting the role of substitute (checklist P4).
- The voice fork tells the control plane which host the call came in on, so an approval link comes back to the host she is actually using.

### Verified live
- Mid-call approval on production: the session was reassigned to her identity mid-call (`reassigned to ... seq 2`), the caller heard the confirmation, and the conversation is in her own journal. Criteria B1-B3 of #2818 now rest on a real call, not on a code path.

## [1.1.0-rc4] - 2026-07-21  (an approval identifies HER)

### Fixed
- Mid-call device approval only set `verified`; it never rebound the session identity. After «Готово, подтвердили» the rest of the call ran under the DEVICE id: she was greeted with no profile, the call was missing from her spoken conversation journal, and the post-call extraction filed her facts under an owner who is not her. The approval now rebinds uid, reloads her memory, carries her name into the greeting and moves the session row.
- `reassign_session()`: a session opened before we knew who was calling follows the identity resolved mid-call, renumbered against HER sequence so two conversations never share a spoken number. Applies to the audio-phrase path as well.

## [1.1.0-staging] - 2026-07-20

Lukas 1.1 build on the fork (staging only; production still on 1.0). Etaps 0-3b + full Gemini 3.x migration.

### Added
- Access gate wired to the cp registry (`VOICE_ACCESS_MODE=registry`): per-recipient audio password + device fingerprint via `POST /api/voice/resolve-access`; a trusted device auto-identifies the caller with no re-auth (ledger P10); the session identity switches to the recipient's `voice_uid` so memory follows the person across devices. Legacy global-phrase gate kept (`VOICE_ACCESS_MODE=phrase`, default). Fail-soft if the control plane is unreachable.
- Env-driven language (`VOICE_LANGUAGE_CODE`, en-US lock removed); default language from user profile.
- Wiring to lukas-cp control plane (`SN_CORE_API_URL`): persona, mail, events, record-voice; `VOICE_AGENT_SLUG`, `VOICE_CAPGAP` kill-switch.
- Local client-side barge-in (mic RMS cuts playback ~170ms); deterministic access-phrase gate.
- Typed memory facts (`fact_type` acute/chronic/preference) + `do_not_store`; memory served via lukas-cp adapter (agent-memory per-family .db) instead of Mesh. `GEMINI_EXTRACT_MODEL` env.

### Changed
- All Gemini 2.5 removed (discontinued for new projects), every call hits Google generativelanguage API directly:
  live -> `gemini-3.1-flash-live-preview`, extraction -> `gemini-3.1-flash-lite` (reasoning off), TTS -> `gemini-3.1-flash-tts-preview`.
- `cleanup_memory` dedups typed facts by text (was by category, which collapsed distinct facts sharing a category).
- Persona: remembering/recording about the caller is memory, not a family delegation (`send_message` reserved for deliver-to-person / real external action).

### Fixed
- Latency p50 5.5s -> ~1.1s (thinking off + flash-live); barge-in ~0.2s (by ear).
- Language pinned ru-RU (fixes ASR code-switch hallucinations); Gemini-3 thought_signature preserved (upstream Flint fix).

### Known issues
- Barge-in: server relays some audio >1.5s after interrupt (barge_probe); connection drops under LTE -> #2762.
- agent-memory FTS is morphology-sensitive (recall by a different word form can miss; the fact is still injected into the prompt).

## [1.0.0] - 2026-05-27

**Repo extraction.** First-time repo creation for the voice adapter, extracted from the codebase it was forked from.

### Provenance

Initial implementation forked wholesale from Lukas (planner #2007, DOCI plan `d1ff0cfe`). The clean RFC-011 three-element split (transport / conversation / memory as separate `adapters/voice/`) is a deferred refactor; this v1 keeps the monolithic backend/main.py inherited from Lukas.

### Layout

- `backend/main.py` -- FastAPI WebSocket bridge to Gemini Native Audio
- `frontend/` -- minimal in-browser mic UI (served from same container)
- `Dockerfile` + `docker-compose.yml` -- containerized; shares a Docker network with the memory store so it can reach it directly
- `systemd/voice-service.service` -- one-shot wrapper that drives `docker compose up/down`

### Scope (v1)

- **Answer-now only.** The assistant talks and remembers. It does NOT yet delegate tasks or hand off to a worker -- that is a later stage (RFC-011 element 2 proper, depends on the Secretary trigger).
- **Monolith.** Transport + conversational front + memory are fused in `backend/main.py` -- inherited from Lukas.

### Notes

- The legacy systemd unit name is replaced by `voice-service.service`, canonical to this repo.
