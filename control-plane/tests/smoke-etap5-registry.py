#!/usr/bin/env python3
"""Etap 5 sub-milestone 1 (cp registry) acceptance -- G1-G8. Runs on hq, hits
lukas-cp on $CP_BASE_URL. No hardcoding: real CRUD + real audio-password /
device-fingerprint auth over the live cp registry. Every run uses a unique TOK
so it is isolated from prior runs in the shared cp.db."""
import json, sys, uuid, urllib.request, urllib.error, urllib.parse

import os
BASE = os.environ.get("CP_BASE_URL", "").rstrip("/")
if not BASE:
    raise SystemExit("CP_BASE_URL is required. This harness deliberately has no default: "
                     "its default used to be the production control plane, and a test "
                     "suite that writes to production by accident is how a fixture "
                     "credential became a live one.")
SVC = os.environ.get("LUKAS_SERVICE_TOKEN", "")
TOK = uuid.uuid4().hex[:8]
VUID = str(uuid.uuid4())
NINA = f"Vera {TOK}"
DIMA = f"Anton {TOK}"
PW = f"orbit meadow lantern {TOK}"         # stored; normalized case/punct-insensitively
FP1 = f"fp-{TOK}-a"
FP2 = f"fp-{TOK}-b"
results = []


def rec(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json", "X-Lukas-Service": SVC})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


# ---- setup: family A with a recipient + a caregiver ------------------------
_, fa = req("POST", "/api/families", {"name": "Ivanov", "language": "ru", "timezone": "Europe/Berlin"})
fid_a = fa["family_id"]
_, rr = req("POST", f"/api/families/{fid_a}/persons", {
    "name": NINA, "is_care_recipient": True, "relation": "grandmother",
    "voice_uid": VUID, "language": "ru", "audio_password": PW})
rid = rr["id"]
_, cr = req("POST", f"/api/families/{fid_a}/persons", {
    "name": DIMA, "is_caregiver": True, "relation": "son", "google_email": f"anton+{TOK}@example.com"})
cid = cr["id"]

# ---- G1 ---------------------------------------------------------------------
st, fam = req("GET", f"/api/families/{fid_a}")
persons = {p["name"]: p for p in fam.get("persons", [])}
g1 = (st == 200 and persons.get(NINA, {}).get("is_care_recipient")
      and persons[NINA]["voice_uid"] == VUID and persons[NINA]["has_audio_password"]
      and persons.get(DIMA, {}).get("is_caregiver"))
rec("G1 family + person CRUD", g1, f"persons={list(persons)}")

# ---- G2 ---------------------------------------------------------------------
req("POST", "/api/care-links", {"caregiver_id": cid, "recipient_id": rid,
                                "receives_digest": 1, "receives_alerts": 1, "can_place_calls": 1})
req("POST", f"/api/persons/{cid}/channels", {"channel_type": "email", "address": f"anton+{TOK}@example.com",
                                             "verified": 1, "is_primary": 1})
st, fam = req("GET", f"/api/families/{fid_a}")
link_ok = any(l["caregiver_id"] == cid and l["recipient_id"] == rid and l["receives_alerts"] == 1
              for l in fam.get("care_links", []))
chan_ok = any(c["channel_type"] == "email" for p in fam["persons"] if p["id"] == cid for c in p["channels"])
rec("G2 care_link + channel", link_ok and chan_ok, f"link={link_ok} chan={chan_ok}")

# ---- G3: device trust + audio-password/fingerprint auth --------------------
_, a = req("POST", "/api/voice/resolve-access", {"fingerprint": FP1})
g3a = a.get("needs_password") is True and not a.get("trusted")
_, b = req("POST", "/api/voice/resolve-access", {"fingerprint": FP1, "phrase": f"orbit meadow lantern {TOK}",
                                                 "label": "grandma phone"})
g3b = (b.get("trusted") and b.get("bound") and b["recipient"]["voice_uid"] == VUID
       and b["recipient"]["family_id"] == fid_a)
_, c = req("POST", "/api/voice/resolve-access", {"fingerprint": FP1})     # no phrase -> trusted (P10)
g3c = c.get("trusted") and c["recipient"]["id"] == rid and "needs_password" not in c
_, d = req("POST", "/api/voice/resolve-access", {"fingerprint": FP2, "phrase": "совсем неправильно"})
g3d = d.get("needs_password") is True and not d.get("trusted")
_, dl = req("GET", f"/api/recipients/{rid}/devices")
one_device = len(dl["devices"]) == 1 and dl["devices"][0]["fingerprint"] == FP1
rec("G3 device trust + audio-password auth", g3a and g3b and g3c and g3d and one_device,
    f"a={g3a} b={g3b} c(P10)={g3c} d={g3d} devices={len(dl['devices'])}")

# ---- G4: de-authorization ---------------------------------------------------
dev_id = dl["devices"][0]["id"] if dl["devices"] else -1
req("POST", f"/api/devices/{dev_id}/revoke")
_, e = req("POST", "/api/voice/resolve-access", {"fingerprint": FP1})
g4a = e.get("needs_password") is True and not e.get("trusted")
_, f = req("POST", "/api/voice/resolve-access", {"fingerprint": FP1, "phrase": PW.lower()})
g4b = f.get("trusted") and f["recipient"]["id"] == rid
rec("G4 de-authorize + re-bind", g4a and g4b, f"revoked->needs_pw={g4a} rebind={g4b}")

# ---- G5: resolve-identity backward-compat ----------------------------------
st, ri = req("GET", "/api/users/resolve-identity?identity=" + urllib.parse.quote(DIMA))
g5a = ri.get("found") and ri.get("name") == DIMA and set(ri) >= {"found", "name", "role", "is_owner", "email"}
st, ri2 = req("GET", "/api/users/resolve-identity?identity=nobody-" + TOK)
g5b = ri2.get("found") is False
rec("G5 resolve-identity compat shape", g5a and g5b, f"anton={g5a} unknown={g5b}")

# ---- G6: isolation ---------------------------------------------------------
_, fb = req("POST", "/api/families", {"name": "Petrov", "language": "ru"})
fid_b = fb["family_id"]
req("POST", f"/api/families/{fid_b}/persons", {"name": f"Вера {TOK}", "is_care_recipient": True,
                                               "voice_uid": str(uuid.uuid4()),
                                               "audio_password": f"погода солнечная {TOK}"})
_, ga = req("POST", "/api/voice/resolve-access", {"fingerprint": f"fp-x-{TOK}", "phrase": PW})
iso_phrase = ga.get("trusted") and ga["recipient"]["family_id"] == fid_a   # A's phrase -> A's recipient
st, famb = req("GET", f"/api/families/{fid_b}")
iso_view = all(p["name"] != NINA for p in famb["persons"]) and len(famb["persons"]) == 1
rec("G6 per-family isolation", iso_phrase and iso_view, f"phrase->A={iso_phrase} B-view-clean={iso_view}")

# ---- G7: invite token + onboarding -----------------------------------------
_, iv = req("POST", f"/api/families/{fid_a}/invite", {"email": f"sister+{TOK}@example.com"})
token = iv["token"]
st, ob = req("POST", "/api/onboarding/email", {"token": token, "google_email": f"sister+{TOK}@example.com",
                                               "name": f"Marta {TOK}"})
g7a = st == 200 and ob.get("family_id") == fid_a
st2, _ = req("POST", "/api/onboarding/email", {"token": token, "google_email": "x@example.com"})   # reuse
g7b = st2 == 400
st3, _ = req("POST", "/api/onboarding/email", {"token": "deadbeef" + TOK, "google_email": "x@example.com"})
g7c = st3 == 400
st, fam = req("GET", f"/api/families/{fid_a}")
katya = next((p for p in fam["persons"] if p["name"] == f"Marta {TOK}"), None)
g7d = bool(katya and katya["is_caregiver"] and any(c["channel_type"] == "email" and c["verified"]
                                                   for c in katya["channels"]))
rec("G7 invite + onboarding", g7a and g7b and g7c and g7d,
    f"bind={g7a} reuse-rej={g7b} bad-rej={g7c} caregiver={g7d}")

# ---- tally -----------------------------------------------------------------
passed = sum(1 for _, ok in results if ok)
print(f"\n=== Etap 5 registry (G1-G7 AUTO): {passed}/{len(results)} PASS ===")
print("G8 (no regression) = smoke-etap1.sh + smoke-etap3b.py green (run separately)")
sys.exit(0 if passed == len(results) else 1)
