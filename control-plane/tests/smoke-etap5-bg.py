#!/usr/bin/env python3
"""Etap 5 break-glass N2: cp /api/alerts/break-glass emails family + logs event.
Runs INSIDE lukas-cp. Caregiver addresses are on example.invalid, which cannot receive mail."""
import json, os, sys, uuid, urllib.request, urllib.error
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
CG = f"care-{TOK}@example.invalid"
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


fid = req("POST", "/admin/api/families", CG, {"name": f"BG {TOK}"})[1]["family_id"]
rid = req("POST", f"/admin/api/families/{fid}/recipients", CG,
          {"name": f"Gran {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
vuid = next(p["voice_uid"] for p in req("GET", f"/admin/api/families/{fid}", CG)[1]["persons"] if p["id"] == rid)

# N2a: known recipient -> alerted >= 1
st, r = req("POST", "/api/alerts/break-glass", None,
            {"voice_uid": vuid, "text": "у меня болит в груди", "session_id": "bg-" + TOK})
# N2b: unknown voice_uid -> alerted 0
st2, r2 = req("POST", "/api/alerts/break-glass", None, {"voice_uid": str(uuid.uuid4()), "text": "x"})
# event logged?
st3, ev = req("GET", f"/api/events?actor=recipient:{vuid}&limit=10")
has_event = any(e.get("event_type") == "break_glass" for e in ev.get("events", []))
n2 = st == 200 and r.get("alerted", 0) >= 1 and bool(r.get("recipient")) and r2.get("alerted") == 0 and has_event
rec("N2 family alert + event (unknown->0)", n2,
    f"alerted={r.get('alerted')} recipient={r.get('recipient')} unknown={r2.get('alerted')} event={has_event}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== break-glass N2: {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
