#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Lukas data export (#2802): everything held about one recipient, in one command,
# in a form a person can actually read.
#
# WHY: portability is not paperwork. Someone who cannot get her own data out does
# not control it, whatever the privacy policy claims (ACL AI principle 1).
#
# Usage: export-recipient.sh <voice_uid> [voice_container] > export.md
set -eu

VUID="${1:?usage: export-recipient.sh <voice_uid> [voice_container]}"
VOICE="${2:-lukas-voice-prod}"

docker exec lukas-cp python -c \
  "import memory,sys; sys.stdout.write(memory.export_recipient(sys.argv[1]))" "$VUID"

if docker ps --format '{{.Names}}' | grep -qx "$VOICE"; then
  echo
  docker exec -w /app/backend "$VOICE" python -c \
    "import asyncio,main,sys; sys.stdout.write(asyncio.run(main.export_conversations('$VUID')))"
else
  echo
  echo "## Your conversations"
  echo
  echo "- Not available: voice container '$VOICE' is not running."
fi
