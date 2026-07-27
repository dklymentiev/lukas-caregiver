#!/usr/bin/env python3
"""#2777 D1: caregiver announce enqueue + pending + gate. Runs INSIDE lukas-cp."""
import json, os, sys, uuid, urllib.request, urllib.error
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
CG = f"anton-{TOK}@example.invalid"
CG2 = f"kate-{TOK}@example.invalid"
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


fid = req("POST", "/admin/api/families", CG, {"name": f"Fam {TOK}", "caregiver_name": "Anton"})[1]["family_id"]
rid = req("POST", f"/admin/api/families/{fid}/recipients", CG,
          {"name": f"Vera {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
req("POST", "/admin/api/families", CG2, {"name": f"Other {TOK}"})  # foreign caregiver

# D1a: enqueue -> ok + attributed source
st, r = req("POST", f"/admin/api/recipients/{rid}/announce", CG, {"text": "прими лекарство в 6 вечера"})
d1a = st == 200 and r.get("ok") and r.get("source") == "Anton"
# D1b: pending list shows it
st, pl = req("GET", f"/admin/api/recipients/{rid}/announces", CG)
d1b = any(m["text"] == "прими лекарство в 6 вечера" and m["source"] == "Anton" for m in pl.get("pending", []))
# D1c: foreign caregiver -> 403
st_f, _ = req("POST", f"/admin/api/recipients/{rid}/announce", CG2, {"text": "x"})
# D1d: empty text -> 400
st_e, _ = req("POST", f"/admin/api/recipients/{rid}/announce", CG, {"text": "  "})
rec("D1 announce enqueue + attributed + pending + gate",
    d1a and d1b and st_f == 403 and st_e == 400,
    f"ok={d1a} source={r.get('source')} pending={d1b} foreign={st_f} empty={st_e}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== #2777 announce D1: {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
