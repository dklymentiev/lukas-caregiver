#!/usr/bin/env python3
"""Etap 5 sub-3 panel acceptance K1-K5. Runs INSIDE the lukas-cp container
(has ADMIN_SESSION_SECRET + itsdangerous). Mints valid session cookies to
simulate two logged-in caregivers and exercises the authed /admin/api endpoints
+ membership gating over the live cp. No hardcoding."""
import json, os, sys, uuid, urllib.request, urllib.error
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
A = f"alice-{TOK}@example.com"
B = f"bob-{TOK}@example.com"
PW = "orbit meadow lantern " + TOK  # unique per run (shared cp.db + tolerant match)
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


# K1: bootstrap create-family links the current caregiver; me lists it; unauth 401
st, r = req("POST", "/admin/api/families", A, {"name": f"Alice Fam {TOK}"})
fidA = r.get("family_id")
st_me, me = req("GET", "/admin/api/me", A)
k1_listed = any(f["family_id"] == fidA for f in me.get("families", []))
st_un, _ = req("POST", "/admin/api/families", None, {"name": "x"})
rec("K1 create-family bootstrap + me + 401", bool(fidA) and k1_listed and st_un == 401,
    f"fid={fidA} listed={k1_listed} unauth={st_un}")

# K2: membership gate -- Bob (own family) cannot read Alice's family
st, rb = req("POST", "/admin/api/families", B, {"name": f"Bob Fam {TOK}"})
fidB = rb.get("family_id")
st_ok, _ = req("GET", f"/admin/api/families/{fidA}", A)
st_forbidden, _ = req("GET", f"/admin/api/families/{fidA}", B)
rec("K2 membership gate", st_ok == 200 and st_forbidden == 403, f"owner={st_ok} foreign={st_forbidden}")

# K3: add recipient with audio password
st, rr = req("POST", f"/admin/api/families/{fidA}/recipients", A,
             {"name": f"Babушка {TOK}", "relation": "grandmother", "language": "ru", "audio_password": PW})
rid = rr.get("id")
st, det = req("GET", f"/admin/api/families/{fidA}", A)
recp = next((p for p in det.get("persons", []) if p.get("id") == rid), None)
rec("K3 add recipient + audio password", bool(rid) and recp and recp["is_care_recipient"] and recp["has_audio_password"],
    f"rid={rid} has_pw={recp and recp['has_audio_password']}")

# K4: bind a device via voice resolve-access, then revoke (owner ok, foreign 403)
FP = f"fp-panel-{TOK}"
req("POST", "/api/voice/resolve-access", None, {"fingerprint": FP, "phrase": PW})  # binds trusted device
st, det = req("GET", f"/admin/api/families/{fidA}", A)
recp = next((p for p in det["persons"] if p.get("id") == rid), None)
dev = (recp.get("devices") or [{}])[0]
did = dev.get("id")
st_foreign, _ = req("POST", f"/admin/api/devices/{did}/revoke", B)
st_ok, rv = req("POST", f"/admin/api/devices/{did}/revoke", A)
rec("K4 device bind + gated revoke", bool(did) and st_foreign == 403 and st_ok == 200 and rv.get("status") == "revoked",
    f"did={did} foreign={st_foreign} owner={st_ok}")

# K5: invite (owner ok -> token + email; foreign 403). Send to a domain that cannot receive mail (no external spam).
st_ok, iv = req("POST", f"/admin/api/families/{fidA}/invite", A, {"email": f"kate-{TOK}@example.invalid"})
st_forbidden, _ = req("POST", f"/admin/api/families/{fidA}/invite", B, {"email": "x@example.invalid"})
rec("K5 invite (gated + email)", st_ok == 200 and iv.get("token") and st_forbidden == 403,
    f"token={bool(iv.get('token'))} email_sent={iv.get('email_sent')} foreign={st_forbidden}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== Etap 5 sub-3 panel (K1-K5): {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
