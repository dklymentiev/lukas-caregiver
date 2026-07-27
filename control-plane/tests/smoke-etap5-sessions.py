#!/usr/bin/env python3
"""Etap 5 runtime sub-A L2/L3: sessions + turns endpoints + membership gating.
Runs INSIDE lukas-cp (itsdangerous + ADMIN_SESSION_SECRET). Sets up a family +
recipient, simulates a recorded session via the unauthed record-voice endpoint
(same rows the fork writes), then checks the caregiver dashboard endpoints and
gating. L1 (the fork actually recording) is verified by a real voice session."""
import json, os, sys, uuid, urllib.request, urllib.error
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
CG1 = f"cg1-{TOK}@example.com"
CG2 = f"cg2-{TOK}@example.com"
SID = "sess-" + TOK
results = []


def rec(n, ok, d=""):
    results.append((n, ok)); print(f"{'PASS' if ok else 'FAIL'}  {n}  {d}")


def req(method, path, email=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if email:
        h["Cookie"] = "lukas_admin=" + SER.dumps({"email": email})
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


# setup: family + recipient (CG1 owns); second family for CG2 (foreign)
fid = req("POST", "/admin/api/families", CG1, {"name": f"Fam {TOK}"})[1]["family_id"]
req("POST", "/admin/api/families", CG2, {"name": f"Other {TOK}"})
rid = req("POST", f"/admin/api/families/{fid}/recipients", CG1,
          {"name": f"Gran {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
vuid = next(p["voice_uid"] for p in req("GET", f"/admin/api/families/{fid}", CG1)[1]["persons"] if p["id"] == rid)

# simulate a recorded session (same shape record_voice_to_bus posts)
req("POST", "/api/messages/record-voice", None, {"identity": vuid, "session_id": SID, "agent": "lukas",
    "turns": [{"role": "user", "text": "Привет, как дела?"}, {"role": "assistant", "text": "Всё хорошо, рад слышать."},
              {"role": "user", "text": "Спина болит немного."}]})

# L2: sessions list (owner) + foreign 403
st, r = req("GET", f"/admin/api/recipients/{rid}/sessions", CG1)
ss = r.get("sessions", [])
this = next((x for x in ss if x["session_id"] == SID), None)
st_f, _ = req("GET", f"/admin/api/recipients/{rid}/sessions", CG2)
rec("L2 sessions list + gate", st == 200 and this and this["turns"] == 3 and this.get("preview") and st_f == 403,
    f"n={len(ss)} turns={this and this['turns']} foreign={st_f}")

# L3: session turns (owner) + foreign 403
st, r = req("GET", f"/admin/api/sessions/{SID}/turns", CG1)
turns = r.get("turns", [])
st_f, _ = req("GET", f"/admin/api/sessions/{SID}/turns", CG2)
rec("L3 session transcript + gate", st == 200 and len(turns) == 3 and turns[0]["role"] == "user" and st_f == 403,
    f"turns={len(turns)} foreign={st_f}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== Etap 5 runtime sub-A (L2-L3): {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
