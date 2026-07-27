#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Lukas retention (#2802): verbatim speech expires, facts and summaries do not.
#
# WHY: before this, word-for-word transcripts of an elderly person's private calls
# were kept indefinitely and were readable in full by a family member through the
# caregiver panel. Under ACL AI principle 1 that is a larger exposure than any
# missing feature, and unlike a missing feature nobody notices it from the outside.
#
# Runs after the daily digest (01:00) so a purge can never race the digest being
# built from the same rows.
set -u
LOG() { echo "[$(date -Is)] $*"; }

DAYS="${LUKAS_RETENTION_DAYS:-30}"

LOG "cp: $(docker exec lukas-cp python -c \
  "import memory,json; print(json.dumps(memory.purge_old_turns($DAYS)))" 2>&1 | tail -1)"

for c in lukas-voice-prod lukas-voice-staging; do
  if docker ps --format '{{.Names}}' | grep -qx "$c"; then
    LOG "$c: $(docker exec -w /app/backend "$c" python -c \
      "import asyncio,main,json; print(json.dumps(asyncio.run(main.purge_old_transcripts($DAYS))))" 2>&1 | tail -1)"
  else
    LOG "$c: not running, skipped"
  fi
done

# 1.0 legacy store (container `lukas`): the old code has no purge function, so clear
# the verbatim text directly. Session/turn metadata (the usage counts) stay. The full
# history may be preserved separately in an offline research archive,
# which nothing here touches.
if docker ps --format "{{.Names}}" | grep -qx lukas; then
  docker cp "$(cd "$(dirname "$0")" && pwd)/purge_1_0.py" lukas:/tmp/purge_1_0.py >/dev/null 2>&1
  LOG "lukas (1.0): $(docker exec -e LUKAS_RETENTION_DAYS="$DAYS" lukas python3 /tmp/purge_1_0.py 2>&1 | tail -1)"
fi
