#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Etap 1 acceptance (task #2751): B1-B6 API shapes + B10 guard unit.
# E2E B7/B8 live in tests/e2e_tools_probe.py (run separately).
set -u
FAILS=0
CP=http://127.0.0.1:8030
ck() { if [ "$2" = "1" ]; then echo "PASS $1"; else echo "FAIL $1 ($3)"; FAILS=$((FAILS+1)); fi; }
J() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null; }

# B1 health host + from voice container
H=$(curl -s -o /dev/null -w "%{http_code}" $CP/health)
ck "B1a cp /health host" "$([ "$H" = "200" ] && echo 1 || echo 0)" "got $H"
V=$(docker exec lukas-voice-staging python -c "import httpx; print(httpx.get('http://lukas-cp:8000/health', timeout=5).status_code)" 2>/dev/null)
ck "B1b cp reachable from voice" "$([ "$V" = "200" ] && echo 1 || echo 0)" "got $V"

# B2 persona
P=$(curl -s "$CP/api/agents/lukas?body=true")
SB=$(echo "$P" | J "len(d.get('specialist_body',''))")
PK=$(echo "$P" | J "int('# Pinned knowledge' in d.get('body_md',''))")
TM=$(echo "$P" | J "int('# Team' in d.get('body_md',''))")
ck "B2a persona specialist_body (${SB} chars)" "$([ "${SB:-0}" -gt 500 ] && echo 1 || echo 0)" "len=$SB"
ck "B2b body_md has Pinned+Team" "$([ "$PK" = "1" ] && [ "$TM" = "1" ] && echo 1 || echo 0)" "pk=$PK tm=$TM"
U=$(curl -s -o /dev/null -w "%{http_code}" "$CP/api/agents/nosuch?body=true")
ck "B2c unknown agent 404" "$([ "$U" = "404" ] && echo 1 || echo 0)" "got $U"

# B3 resolve-identity
R1=$(curl -s "$CP/api/users/resolve-identity?identity=anton" | J "int(d['found'] and d['name']=='Антон' and d['is_owner'] and '@' in d['email'])")
R2=$(curl -s "$CP/api/users/resolve-identity?identity=stranger" | J "int(d['found']==False)")
ck "B3a known identity" "$([ "$R1" = "1" ] && echo 1 || echo 0)" "$R1"
ck "B3b unknown identity" "$([ "$R2" = "1" ] && echo 1 || echo 0)" "$R2"

# B4 mail round-trip
MID=$(curl -s -X POST "$CP/api/messages/send" -H "Remote-User: lukas" -H "Content-Type: application/json" -d '{"to":"ops","body":"smoke: проверка почты","channel":"internal"}' | J "d['id']")
ck "B4a send returns id" "$([ -n "${MID:-}" ] && [ "${MID:-0}" -ge 1 ] && echo 1 || echo 0)" "id=$MID"
IB=$(curl -s "$CP/api/messages/inbox?limit=12" -H "Remote-User: ops" | J "int(any(m['id']==$MID and m['direction']=='inbound' and m['channel_type']=='internal' and m['sender']=='lukas' and m['recipient']=='ops' and m['status']=='new' and 'проверка' in m['content'] for m in d['conversation']))")
ck "B4b inbox shape+content" "$([ "$IB" = "1" ] && echo 1 || echo 0)" "$IB"

# B5 events round-trip + since filter
NOW=$(date -u +%Y-%m-%dT%H:%M:%S)
EID=$(curl -s -X POST "$CP/api/events" -H "Content-Type: application/json" -d '{"actor":"agent:ops","event_type":"tool.succeeded","entity_id":"smoke:1","payload":{"result":"ok"}}' | J "d['id']")
EV=$(curl -s "$CP/api/events?actor=agent:ops&since=$NOW&limit=10" | J "int(any(e['id']==$EID and e['event_type']=='tool.succeeded' for e in d['events']))")
EO=$(curl -s "$CP/api/events?actor=agent:ops&since=2099-01-01T00:00:00&limit=10" | J "len(d['events'])")
ck "B5a event round-trip" "$([ "$EV" = "1" ] && echo 1 || echo 0)" "ev=$EV"
ck "B5b since filter excludes" "$([ "$EO" = "0" ] && echo 1 || echo 0)" "got $EO"

# B6 record-voice
RV=$(curl -s -X POST "$CP/api/messages/record-voice" -H "Content-Type: application/json" -d '{"identity":"anton","turns":[{"role":"user","text":"тест"},{"role":"assistant","text":"ответ"}],"session_id":"smoke","agent":"lukas"}' | J "d['stored']")
ck "B6 record-voice stores turns" "$([ "$RV" = "2" ] && echo 1 || echo 0)" "stored=$RV"

# B10 guard unit (inside voice container, real function)
G=$(docker exec lukas-voice-staging python -c "
from backend.main import _claims_action
a = _claims_action('Я отправил сообщение Антону')
b = _claims_action('I have sent the email')
c = _claims_action('Сейчас отправлю, минутку')
print(int(a and b and not c))" 2>/dev/null)
ck "B10 guard claims-detector" "$([ "$G" = "1" ] && echo 1 || echo 0)" "got $G"

echo "---"; [ $FAILS -eq 0 ] && echo "ALL PASS" || echo "$FAILS FAILED"; exit $([ $FAILS -eq 0 ] && echo 0 || echo 1)
