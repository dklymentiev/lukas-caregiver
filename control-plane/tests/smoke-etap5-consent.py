#!/usr/bin/env python3
"""#2775 C1 (consent record + expose) + C4 (crypto-erase + isolation). Runs
INSIDE lukas-cp. Caregiver emails @example.invalid catch-all."""
import json, os, sys, uuid, urllib.request, urllib.error, urllib.parse
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
CG = f"cg-{TOK}@example.invalid"
CG2 = f"cg2-{TOK}@example.invalid"
VUID = str(uuid.uuid4())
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


# setup: family + recipient (voice_uid=VUID) + a foreign family
fid = req("POST", "/admin/api/families", CG, {"name": f"Fam {TOK}"})[1]["family_id"]
rid = req("POST", f"/admin/api/families/{fid}/recipients", CG,
          {"name": f"Gran {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
# set the recipient's voice_uid to our known VUID (panel generates one; override via a 2nd recipient is messy)
# -> read the generated voice_uid and use it
VUID = next(p["voice_uid"] for p in req("GET", f"/admin/api/families/{fid}", CG)[1]["persons"] if p["id"] == rid)
fid2 = req("POST", "/admin/api/families", CG2, {"name": f"Other {TOK}"})[1]["family_id"]

# C1a: record consent (first wins)
st, r1 = req("POST", "/api/consent", None, {"voice_uid": VUID, "text": "да, я согласна"})
st, r2 = req("POST", "/api/consent", None, {"voice_uid": VUID, "text": "передумала"})  # ignored (first wins)
st, fam = req("GET", f"/admin/api/families/{fid}", CG)
p = next(x for x in fam["persons"] if x["id"] == rid)
c1 = (r1.get("recorded") and not r1.get("already") and r2.get("already")
      and p.get("consent_disclosed") and p.get("consent_text") == "да, я согласна")
rec("C1 consent recorded + first-wins + exposed", c1,
    f"disclosed={p.get('consent_disclosed')} text={p.get('consent_text')!r} 2nd_already={r2.get('already')}")

# C1b: resolve-access exposes consent_disclosed
st, acc = req("POST", "/api/voice/resolve-access", None, {"fingerprint": VUID, "phrase": f"lantern {TOK}"})
rec("C1b resolve exposes consent_disclosed", acc.get("recipient", {}).get("consent_disclosed") is True,
    f"={acc.get('recipient',{}).get('consent_disclosed')}")

# C4a: seed memory then crypto-erase (authed caregiver) -> zero recall
guid = "doc_" + uuid.UUID(VUID).hex[:16]
req("PUT", f"/doc/{guid}", None, {"content": json.dumps({"profile": {"name": "Gran"},
    "queue": [{"id": "f1", "fact_type": "chronic", "category": "health", "text": "секретный факт lantern", "status": "active"}]}),
    "tags": ["type:voice-memory"], "source": "test"})
st_f, _ = req("DELETE", f"/admin/api/recipients/{rid}/data", CG2)   # foreign -> 403
st_ok, er = req("DELETE", f"/admin/api/recipients/{rid}/data", CG)  # owner
st_g, _ = req("GET", f"/{guid}")
st_r, rr = req("GET", f"/api/memory/recall?uid={VUID}&q=" + urllib.parse.quote("lantern"))
c4 = st_f == 403 and st_ok == 200 and er.get("erased") and st_g == 404 and rr.get("facts") == []
rec("C4 crypto-erase (gated) + zero recall", c4,
    f"foreign={st_f} erased={er.get('erased')} get={st_g} recall={len(rr.get('facts',[]))}")

# C4b: isolation -- CG (family A) forbidden on family B
st_iso, _ = req("GET", f"/admin/api/families/{fid2}", CG)
rec("C4b per-family isolation", st_iso == 403, f"A->B={st_iso}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== #2775 consent C1+C4: {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
