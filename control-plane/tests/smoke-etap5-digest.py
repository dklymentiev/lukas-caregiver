#!/usr/bin/env python3
"""Etap 5 runtime sub-B M1-M3: "как там мама" status + daily digest + send.
Runs INSIDE lukas-cp. Sets up a family+recipient, simulates a session
(record-voice) + a memory blob (summary + acute fact), then checks status /
digest / send endpoints + gating. Caregiver emails use @example.invalid (catch-all)
so the digest send does not spam external addresses."""
import json, os, sys, uuid, urllib.request, urllib.error
from datetime import datetime, timezone
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
CG1 = f"care1-{TOK}@example.invalid"
CG2 = f"care2-{TOK}@example.invalid"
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
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


fid = req("POST", "/admin/api/families", CG1, {"name": f"Fam {TOK}"})[1]["family_id"]
req("POST", "/admin/api/families", CG2, {"name": f"Other {TOK}"})
rid = req("POST", f"/admin/api/families/{fid}/recipients", CG1,
          {"name": f"Gran {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
vuid = next(p["voice_uid"] for p in req("GET", f"/admin/api/families/{fid}", CG1)[1]["persons"] if p["id"] == rid)
guid = "doc_" + uuid.UUID(vuid).hex[:16]

# simulate a call today + a memory blob with a summary + an acute fact
req("POST", "/api/messages/record-voice", None, {"identity": vuid, "session_id": SID, "agent": "lukas",
    "turns": [{"role": "user", "text": "Привет"}, {"role": "assistant", "text": "Рад слышать"}]})
mem = {"profile": {"name": f"Gran {TOK}"}, "queue": [
    {"id": "s1", "subtype": "system", "category": "conversation_summary", "status": "active",
     "text": "Talked about her garden and felt cheerful today."},
    {"id": "a1", "subtype": "learn", "fact_type": "acute", "category": "health", "status": "active",
     "text": "Slept badly last night, some back pain."}]}
req("PUT", f"/doc/{guid}", None, {"content": json.dumps(mem), "tags": ["type:voice-memory"], "source": "test"})

# M1 status
st, s = req("GET", f"/admin/api/recipients/{rid}/status", CG1)
st_f, _ = req("GET", f"/admin/api/recipients/{rid}/status", CG2)
m1 = (st == 200 and s.get("last_call") and s.get("calls_7d", 0) >= 1
      and "garden" in s.get("latest_summary", "") and any("back pain" in n for n in s.get("notable", []))
      and st_f == 403)
rec("M1 status + gate", m1, f"calls7={s.get('calls_7d')} notable={len(s.get('notable',[]))} foreign={st_f}")

# M2 digest text
st, d = req("GET", f"/admin/api/families/{fid}/digest", CG1)
txt = d.get("digest", "")
st_f, _ = req("GET", f"/admin/api/families/{fid}/digest", CG2)
m2 = (st == 200 and f"Gran {TOK}" in txt and "call(s) today" in txt and "garden" in txt
      and "Worth a look" in txt and st_f == 403)
rec("M2 digest text + gate", m2, f"foreign={st_f} len={len(txt)}")

# M3 send
st, r = req("POST", f"/admin/api/families/{fid}/digest/send", CG1)
st_f, _ = req("POST", f"/admin/api/families/{fid}/digest/send", CG2)
m3 = st == 200 and r.get("count", 0) >= 1 and CG1 in r.get("sent", []) and st_f == 403
rec("M3 digest send + gate", m3, f"sent={r.get('count')} foreign={st_f}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== Etap 5 runtime sub-B (M1-M3): {passed}/{len(results)} PASS ===")
print(f"digest preview:\n{txt}")
sys.exit(0 if passed == len(results) else 1)
