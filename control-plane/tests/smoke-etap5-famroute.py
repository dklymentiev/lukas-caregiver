#!/usr/bin/env python3
"""#2776 P1-P2: family message delivery by name + caregiver inbox. Runs INSIDE
lukas-cp. Caregiver emails @example.invalid (catch-all)."""
import json, os, sys, uuid, urllib.request, urllib.error
from itsdangerous import URLSafeTimedSerializer

BASE = "http://localhost:8000"
TOK = uuid.uuid4().hex[:8]
SER = URLSafeTimedSerializer(os.environ["ADMIN_SESSION_SECRET"], salt="session")
DIMA = f"anton-{TOK}@example.invalid"
KATE = f"kate-{TOK}@example.invalid"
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


# family: recipient Vera + caregiver Anton (session as Anton) + caregiver Marta (invited)
fid = req("POST", "/admin/api/families", DIMA, {"name": f"Fam {TOK}", "caregiver_name": "Anton"})[1]["family_id"]
rid = req("POST", f"/admin/api/families/{fid}/recipients", DIMA,
          {"name": f"Vera {TOK}", "audio_password": f"lantern {TOK}"})[1]["id"]
vuid = next(p["voice_uid"] for p in req("GET", f"/admin/api/families/{fid}", DIMA)[1]["persons"] if p["id"] == rid)
# add Marta as a 2nd caregiver via invite+onboard
tok = req("POST", f"/admin/api/families/{fid}/invite", DIMA, {"email": KATE})[1]["token"]
req("POST", "/api/onboarding/email", None, {"token": tok, "google_email": KATE, "name": "Marta"})

# P1a: deliver to "Anton" by name -> only Anton
st, r = req("POST", "/api/family/message", None, {"voice_uid": vuid, "to": "Anton", "text": "у меня всё хорошо"})
p1a = st == 200 and r.get("delivered") and r.get("to") == ["Anton"]
# P1b: unknown voice_uid -> not delivered
st2, r2 = req("POST", "/api/family/message", None, {"voice_uid": str(uuid.uuid4()), "to": "Anton", "text": "x"})
# P1c: no-name -> fallback all caregivers
st3, r3 = req("POST", "/api/family/message", None, {"voice_uid": vuid, "text": "напоминание всем"})
p1c = r3.get("delivered") and set(r3.get("to", [])) == {"Anton", "Marta"}
rec("P1 deliver by name + fallback + unknown->no",
    p1a and r2.get("delivered") is False and p1c,
    f"byname={r.get('to')} unknown={r2.get('delivered')} fallback={r3.get('to')}")

# P2: Anton's inbox shows the by-name msg + the fallback; Marta sees only the fallback
st, d_in = req("GET", "/admin/api/inbox", DIMA)
st, k_in = req("GET", "/admin/api/inbox", KATE)
d_texts = [m["content"] for m in d_in.get("messages", [])]
k_texts = [m["content"] for m in k_in.get("messages", [])]
p2 = ("у меня всё хорошо" in d_texts and "напоминание всем" in d_texts
      and "напоминание всем" in k_texts and "у меня всё хорошо" not in k_texts
      and d_in.get("unread", 0) >= 2)
rec("P2 caregiver inbox (scoped + unread)", p2,
    f"anton={len(d_texts)}/unread{d_in.get('unread')} kate={len(k_texts)}")

# P2b: mark read
if d_in.get("messages"):
    mid = d_in["messages"][0]["id"]
    req("POST", f"/admin/api/inbox/{mid}/read", DIMA)
    st, d2 = req("GET", "/admin/api/inbox", DIMA)
    p2b = d2.get("unread", 9) == d_in.get("unread", 0) - 1
    rec("P2b mark read", p2b, f"unread {d_in.get('unread')} -> {d2.get('unread')}")

passed = sum(1 for _, ok in results if ok)
print(f"\n=== #2776 P1-P2: {passed}/{len(results)} PASS ===")
sys.exit(0 if passed == len(results) else 1)
