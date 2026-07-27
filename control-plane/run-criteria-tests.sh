#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Acceptance criteria suite for #2796 (privacy half) -- the regression guard.
#
# Runs the criteria across BOTH containers: the voice fork owns the session
# journal, transcripts and the delete flow; the control plane owns the verbatim
# turns, the memory blob and the searchable facts. A criterion that spans them
# (delete really deleted everywhere) can only be checked from outside both.
#
# Every check queries the store itself. Asserting on return codes would miss the
# one regression that matters: a delete that reports success and leaves the
# extracted facts behind, ready to resurface on her next call.
#
# Usage: run-criteria-tests.sh [voice_container] [control_plane_container]
#        defaults: lukas-voice-staging, lukas-cp   (or $VOICE_CONTAINER / $CP_CONTAINER)
#
# BOTH containers are arguments. The control-plane half used to be the literal string
# `lukas-cp` in eight places, so the Makefile's documented CP_CONTAINER knob did
# nothing and this suite always wrote into whichever container happened to carry that
# name -- which, on the machine this was developed on, was the production one. The
# checks below INSERT into and DELETE from person, family, voice_turns and events.
# Point them somewhere you are willing to lose.
set -u

VOICE="${1:-${VOICE_CONTAINER:-lukas-voice-staging}}"
# No default. This suite writes: it creates families, people and devices, and a run
# aimed at the wrong container writes them into a real deployment. The benchmark harness
# had the same defect and the same fix; this one was missed because its default happened
# to be correct on the machine it was written on.
CP="${2:-${CP_CONTAINER:-}}"
if [ -z "$CP" ]; then
  echo "CP_CONTAINER (or a second argument) is required: this suite writes to whatever" >&2
  echo "control plane it is given, and has no safe default." >&2
  exit 2
fi
T_UID="${T_UID:-$(cat /proc/sys/kernel/random/uuid)}"
OUT="$(mktemp)"

v() { docker exec -i -e "T_UID=$T_UID" -e "T_SID=${T_SID:-}" -w /app/backend "$VOICE" python /tmp/criteria_voice.py "$@"; }
c() { docker exec -i -e "T_UID=$T_UID" -e "T_SID=${T_SID:-}" "$CP" python /tmp/criteria_cp.py "$@"; }

echo "== #2796 acceptance criteria =="
echo "voice container : $VOICE"
echo "cp container    : $CP"
echo "throwaway uid   : $T_UID"
echo

docker cp "$(dirname "$0")/tests/criteria_voice.py" "$VOICE:/tmp/criteria_voice.py" >/dev/null
docker cp "$(dirname "$0")/tests/criteria_cp.py" "$CP:/tmp/criteria_cp.py" >/dev/null
docker cp "$(dirname "$0")/tests/callback_probe.py" "$CP:/tmp/callback_probe.py" >/dev/null
docker cp "$(dirname "$0")/tests/identity_anomaly_probe.py" "$CP:/tmp/identity_anomaly_probe.py" >/dev/null
docker cp "$(dirname "$0")/tests/name_match_probe.py" "$CP:/tmp/name_match_probe.py" >/dev/null
docker cp "$(dirname "$0")/tests/enroll_probe.py" "$CP:/tmp/enroll_probe.py" >/dev/null
docker cp "$(dirname "$0")/tests/cpauth_probe.py" "$CP:/tmp/cpauth_probe.py" >/dev/null
docker cp "$(dirname "$0")/tests/erase_probe.py" "$CP:/tmp/erase_probe.py" >/dev/null

{
  # Release hygiene, on the SOURCE rather than in a container: a fork leaves
  # traces that are invisible from inside the project. Every check exists because
  # the thing it forbids was actually found here.
  python3 "$(dirname "$0")/tests/release_hygiene_probe.py" || true
  v detectors
  v logout
  v repeat
  SETUP="$(v setup)"; echo "$SETUP" | grep -v '^SID='
  T_SID="$(echo "$SETUP" | sed -n 's/^SID=//p')"
  export T_SID
  c before
  v delete
  c after
  c c3b
  v next
  v nostamp
  v retention
  c retention
  c consent
  v export
  c export
  v memory
  # #2818: a call follows the identity resolved mid-call
  v identity
  c blob
  # 2774 level 0: a request to be called must not read like an FYI
  docker exec -i "$CP" python /tmp/callback_probe.py
  # device_auth_probe, role_switch_probe and identity_v2_probe used to run here. All
  # three exercised /api/voice/resolve-access and the audio_password column -- the
  # spoken-phrase identity model, deleted in 1.1. They were correctly left out of the
  # published tree and incorrectly left in this script, so the suite could not run from
  # a clean clone at all. Their subject matter is now covered by enroll_probe.py and
  # cpauth_probe.py, which test the credential that replaced it.
  docker exec -i "$CP" python /tmp/identity_anomaly_probe.py
  # 0.18.0: a ward named in any grammatical case still resolves
  docker exec -i "$CP" python /tmp/name_match_probe.py
  # 1.1: the credential that replaced the spoken phrase, and the route guard. These
  # were run by hand and quoted in the release notes while the gate that is supposed to
  # protect them ran a probe for the model they replaced. A check nobody runs is a
  # comment.
  docker exec -i "$CP" python /tmp/enroll_probe.py
  docker exec -i "$CP" python /tmp/cpauth_probe.py
  # Erase really erases. Nothing in this suite asserted anything about the
  # transcripts or the messages after a delete-everything, which is how a button
  # that unlinked one store out of three reported success for months.
  docker exec -i "$CP" python /tmp/erase_probe.py
  # Announce delivery. A message from the family used to be spent the moment it
  # entered the prompt, so a call that never mentioned it consumed it in silence.
  # Source is the voice repo, like the turn-boundary probe; a missing source is a
  # SKIP and never a silent pass.
  ANNSRC="${ANNSRC:-$(cd "$(dirname "$0")/../voice" && pwd)/tests/announce_probe.py}"
  if [ ! -f "$ANNSRC" ]; then
    echo "SKIP announce probe source not found at $ANNSRC"
  else
    docker cp "$ANNSRC" "$VOICE":/tmp/announce_probe.py >/dev/null 2>&1
    docker exec -i "$VOICE" python /tmp/announce_probe.py
  # Intent across languages. Everything the caller can ASK FOR ran on Russian and
  # Ukrainian word lists, so for most of the world none of it existed.
  INTSRC="${INTSRC:-$(cd "$(dirname "$0")/../voice" && pwd)/tests/intent_probe.py}"
  if [ ! -f "$INTSRC" ]; then
    echo "SKIP intent probe source not found at $INTSRC"
  else
    docker cp "$INTSRC" "$VOICE":/tmp/intent_probe.py >/dev/null 2>&1
    docker exec -i "$VOICE" python /tmp/intent_probe.py
  fi
  fi
  # rc9 regression: _flush_user must survive a REAL turn boundary (a live Gemini
  # call crossing turnComplete/toolCall). The nightly had no live-session probe,
  # which is exactly how the rc8 UnboundLocalError reached prod and silenced every
  # call. Source is the voice repo (the probe is not baked into the image); a crash
  # here is a hard FAIL, a missing source or dead Gemini is a SKIP, never a silent pass.
  TBSRC="${TBSRC:-$(cd "$(dirname "$0")/../voice" && pwd)/tests/e2e_tools_probe.py}"
  if [ ! -f "$TBSRC" ]; then
    echo "SKIP turn_boundary probe source not found at $TBSRC"
  else
    docker cp "$TBSRC" "$VOICE":/tmp/e2e_tools_probe.py >/dev/null 2>&1
    TB=$(timeout 90 docker exec -e MODE=delegate "$VOICE" python /tmp/e2e_tools_probe.py 2>&1)
    # The probe predates the enrollment requirement: it opens a socket with no device
    # credential, so on a stack with VOICE_REQUIRE_ENROLLMENT=on the service refuses it
    # and the client sees a clean close. That is the service working, not _flush_user
    # crashing, and reporting it as FAIL trained everyone to ignore a red line here.
    if echo "$TB" | grep -q "ConnectionClosedOK" && ! echo "$TB" | grep -q "UnboundLocalError"; then
      echo "SKIP turn_boundary probe has no enrolled device; this stack requires one"
    elif echo "$TB" | grep -q "UnboundLocalError\|Traceback (most recent call last)"; then
      echo "FAIL turn_boundary _flush_user crashed on a live turn boundary"
    elif echo "$TB" | grep -qi "tool: send_message\|heard:"; then
      echo "PASS turn_boundary live turn boundary crossed without crashing _flush_user"
    else
      echo "SKIP turn_boundary no live Gemini response (environmental)"
    fi
    # Single-quoted: the inner double quotes used to close the outer ones, so this
    # never ran and the `|| true` hid it.
    docker exec "$VOICE" python -c 'import sqlite3;c=sqlite3.connect("/data/voice.db");c.execute("DELETE FROM users WHERE name=?",("Probe",));c.commit()' 2>/dev/null || true
  fi
} 2>&1 | tee "$OUT"

v teardown >/dev/null 2>&1
c teardown >/dev/null 2>&1

ERR=$(grep -c 'Traceback (most recent call last)' "$OUT" || true)
PASS=$(grep -c '^PASS' "$OUT" || true)
FAIL=$(grep -c '^FAIL' "$OUT" || true)
SKIP=$(grep -c '^SKIP' "$OUT" || true)
echo
echo "== $PASS passed, $FAIL failed, $SKIP not automated, $ERR phases crashed =="
rm -f "$OUT"
[ "$FAIL" -eq 0 ] && [ "$ERR" -eq 0 ]
