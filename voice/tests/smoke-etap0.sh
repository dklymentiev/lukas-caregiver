#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Etap 0 acceptance checks (task #2750). Part A = automated probes (A1-A4).
# Part B (--after-manual) = post-voice-session checks (A5, A8).
# Each check prints PASS/FAIL; exit 1 if any FAIL.
set -u
FAILS=0
ck() { if [ "$2" = "1" ]; then echo "PASS $1"; else echo "FAIL $1 ($3)"; FAILS=$((FAILS+1)); fi; }

if [ "${1:-}" != "--after-manual" ]; then
  # A1 health
  L=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/health)
  ck "A1a local /health" "$([ "$L" = "200" ] && echo 1 || echo 0)" "got $L"
  E=$(curl -s -o /dev/null -w "%{http_code}" https://staging.lukas.example.org/health)
  ck "A1b external /health" "$([ "$E" = "200" ] && echo 1 || echo 0)" "got $E"

  # No literal en-US lock left in code
  N=$(grep -c "\"en-US\"" "${REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}/backend/main.py")
  ck "A2a no hardcoded en-US in code" "$([ "$N" = "0" ] && echo 1 || echo 0)" "$N occurrences"

  # WS probe: init a session from inside the container, wait for ready (triggers [setup] log)
  docker exec lukas-voice-staging python - << "PY"
import asyncio, json, websockets, sys, uuid
async def probe():
    async with websockets.connect("ws://localhost:8001/ws") as ws:
        await ws.send(json.dumps({"uid": str(uuid.uuid4()), "voice": "Aoede",
            "local_time": "2026-07-20 15:00", "timezone": "America/Springfield",
            "ua": "smoke-etap0", "sw": 800, "sh": 600}))
        for _ in range(20):
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if m.get("type") == "status" and m.get("text") == "ready":
                print("WS_READY"); return 0
            if m.get("type") == "error":
                print("WS_ERROR: " + str(m)); return 1
    return 1
sys.exit(asyncio.run(probe()))
PY
  ck "A4a session reaches ready with cp absent" "$([ "$?" = "0" ] && echo 1 || echo 0)" "ws probe failed"

  sleep 2
  LOGS=$(docker logs lukas-voice-staging --since 3m 2>&1)
  echo "$LOGS" | grep -q "\[setup\] .*ru-RU"; ck "A2b setup shows ru-RU" "$([ "$?" = "0" ] && echo 1 || echo 0)" "no [setup] ru-RU line"
  echo "$LOGS" | grep -q "\[setup\] .*tools=4"; ck "A3 four tools declared" "$([ "$?" = "0" ] && echo 1 || echo 0)" "tools!=4"
  echo "$LOGS" | grep -q "\[persona\] core fetch failed"; ck "A4b persona fetch failed SOFT" "$([ "$?" = "0" ] && echo 1 || echo 0)" "no fail-soft line"
  echo "$LOGS" | grep -q "Traceback"; ck "A4c no tracebacks" "$([ "$?" = "1" ] && echo 1 || echo 0)" "traceback present"
else
  LOGS=$(docker logs lukas-voice-staging --since 60m 2>&1)
  # A8: stitched phrases -- average length of User said lines > 15 chars
  AVG=$(echo "$LOGS" | grep -oP "User said: \K.*" | awk "{s+=length(\$0); n++} END {print (n? int(s/n) : 0)}")
  ck "A8 stitched phrases (avg ${AVG} chars)" "$([ "${AVG:-0}" -gt 15 ] && echo 1 || echo 0)" "avg $AVG <= 15"
  # A5: memory pipeline works (round-trip via dedicated probe file + clean saves)
  docker cp "${REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}/tests/mesh_probe.py" lukas-voice-staging:/tmp/mesh_probe.py >/dev/null
  RT=$(docker exec lukas-voice-staging python /tmp/mesh_probe.py 2>/dev/null | tail -1)
  ck "A5a mesh doc round-trip" "$([ "$RT" = "OK" ] && echo 1 || echo 0)" "$RT"
  SF=$(docker logs lukas-voice-staging --since 30m 2>&1 | grep -c "Mesh save failed")
  ck "A5b saves clean (fail=$SF in 30m)" "$([ "$SF" = "0" ] && echo 1 || echo 0)" "fail=$SF"
fi
echo "---"; [ $FAILS -eq 0 ] && echo "ALL PASS" || echo "$FAILS FAILED"; exit $([ $FAILS -eq 0 ] && echo 0 || echo 1)
