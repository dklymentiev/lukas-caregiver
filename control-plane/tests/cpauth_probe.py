#!/usr/bin/env python3
"""Acceptance criteria CP1-CP12: the control plane refuses callers it cannot identify.

Runs INSIDE the control-plane container against the live app. What is being guarded
against is a review finding with a list attached: twenty-seven routes answered anybody
who could reach the port, among them reading a person's whole memory, erasing it,
forging an emergency alert to her family, and queueing words to be spoken aloud to her.

The checks are written so that a route added later without a decision fails CP1, rather
than quietly becoming the twenty-eighth.
"""
import json
import sys
import uuid

sys.path.insert(0, "/app")
import httpx     # noqa: E402
import admin     # noqa: E402
import app as cpapp  # noqa: E402
import cpauth    # noqa: E402
import registry  # noqa: E402

CP = "http://127.0.0.1:8000"

_fails = []


def rec(cid, ok, detail=""):
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def call(method, path, **kw):
    return httpx.request(method, CP + path, timeout=10, **kw)


def main():
    # CP1 -- every route the app serves has been classified.
    missing = cpauth.unclassified(cpapp.app.routes)
    rec("CP1", not missing,
        "every route is classified public/panel/service (%s)"
        % (missing if missing else "none unclassified"))

    # CP2 -- the classification covers what the review actually found. Each of these was
    # named in F6 as unauthenticated; each must now refuse an anonymous caller.
    named = [
        ("GET", "/api/families/some-family"), ("GET", "/api/memory/recall?q=x"),
        ("DELETE", "/api/memory/doc_deadbeefdeadbeef"),
        ("DELETE", "/api/conversations/whatever"),
        ("POST", "/api/alerts/break-glass"), ("POST", "/api/family/message"),
        ("GET", "/api/family/turns?voice_uid=x"), ("GET", "/api/caregiver/context"),
        ("POST", "/api/caregiver/announce"), ("POST", "/api/consent"),
        ("POST", "/api/families/f/invite"), ("POST", "/api/onboarding/email"),
        ("POST", "/api/families/f/persons"), ("PUT", "/doc/doc_deadbeefdeadbeef"),
        ("GET", "/doc_deadbeefdeadbeef"), ("POST", "/api/events"),
        ("GET", "/api/events"), ("POST", "/api/messages/send"),
        ("GET", "/api/messages/inbox"), ("POST", "/api/care-links"),
        ("POST", "/api/persons/1/channels"), ("GET", "/api/users/resolve-identity?identity=admin"),
        ("POST", "/api/voice/resolve-device"), ("POST", "/api/devices/rotate"),
        ("POST", "/api/devices/logout"), ("POST", "/api/devices/request-approval"),
        ("POST", "/api/person/notes-seen"), ("POST", "/api/messages/record-voice"),
    ]
    open_now = []
    for m, p in named:
        r = call(m, p, json={} if m in ("POST", "PUT", "DELETE") else None)
        if r.status_code not in (401, 403):
            open_now.append("%s %s -> %d" % (m, p, r.status_code))
    rec("CP2", not open_now,
        "%d formerly-open internal routes all refuse an anonymous caller (%s)"
        % (len(named), open_now[:3] if open_now else "none open"))

    # CP3 -- the three device routes that leaked or destroyed are gone, not merely gated.
    gone = []
    for m, p in (("GET", "/api/recipients/1/devices"), ("POST", "/api/voice/logout"),
                 ("POST", "/api/devices/1/revoke")):
        r = call(m, p, json={})
        if r.status_code != 404:
            gone.append("%s %s -> %d" % (m, p, r.status_code))
    rec("CP3", not gone,
        "the fingerprint-disclosing and unauthenticated-logout routes no longer exist (%s)"
        % (gone if gone else "all 404"))

    # CP4 -- the service token opens the internal routes, and only the right one does.
    good = {"X-Lukas-Service": cpauth.SERVICE_TOKEN}
    bad = {"X-Lukas-Service": "not-the-token-" + uuid.uuid4().hex}
    r_ok = call("GET", "/api/users/resolve-identity?identity=nobody", headers=good)
    r_bad = call("GET", "/api/users/resolve-identity?identity=nobody", headers=bad)
    rec("CP4", r_ok.status_code == 200 and r_bad.status_code == 401,
        "the right token is accepted (%d) and a wrong one is not (%d)"
        % (r_ok.status_code, r_bad.status_code))

    # CP5 -- panel routes need a caregiver session, not the service token.
    r_none = call("GET", "/admin/api/me")
    r_svc = call("GET", "/admin/api/me", headers=good)
    email = "cpauth-%s@example.invalid" % uuid.uuid4().hex[:6]
    ck = {"lukas_admin": admin._session.dumps({"email": email})}
    r_sess = call("GET", "/admin/api/me", cookies=ck)
    rec("CP5", r_none.status_code == 401 and r_svc.status_code == 401 and r_sess.status_code == 200,
        "panel needs a session; the service token does not substitute for one (%d/%d/%d)"
        % (r_none.status_code, r_svc.status_code, r_sess.status_code))

    # CP6 -- a session for a stranger still cannot read another family. The per-route
    # membership check is the second lock, and this layer must not have replaced it.
    fid = registry.new_family("cpauth-%s" % uuid.uuid4().hex[:6])
    try:
        r = call("GET", "/admin/api/families/" + fid, cookies=ck)
        rec("CP6", r.status_code == 403,
            "a signed-in stranger is still refused another family (%d)" % r.status_code)

        # CP7 -- the invite chain that made a takeover possible: mint an invite for a
        # family you are not in, bind your own address, become its caregiver.
        r1 = call("POST", "/api/families/%s/invite" % fid, json={"email": email})
        r2 = call("POST", "/api/onboarding/email",
                  json={"token": "anything", "google_email": email})
        rec("CP7", r1.status_code in (401, 403) and r2.status_code in (401, 403),
            "the invite -> onboarding takeover chain is closed (%d/%d)"
            % (r1.status_code, r2.status_code))
    finally:
        import sqlite3
        con = sqlite3.connect("/data/cp.db")
        con.execute("DELETE FROM message WHERE from_person_id IN (SELECT id FROM person WHERE family_id=?) OR to_person_id IN (SELECT id FROM person WHERE family_id=?)", (fid, fid))
        con.execute("DELETE FROM person WHERE family_id=?", (fid,))
        con.execute("DELETE FROM family WHERE family_id=?", (fid,))
        con.commit()
        con.close()

    # CP8 -- public routes stay public. A guard that locks the front door on the
    # caregiver reading her email at midnight has broken the product to protect it.
    pub = []
    for m, p in (("GET", "/health"), ("GET", "/admin"), ("GET", "/admin/ping"),
                 ("GET", "/admin/device/approve?token=nope"),
                 ("GET", "/device/refuse?token=nope")):
        r = call(m, p)
        if r.status_code in (401, 403):
            pub.append("%s %s -> %d" % (m, p, r.status_code))
    rec("CP8", not pub, "health, panel shell and the emailed decision links stay reachable (%s)"
        % (pub if pub else "all reachable"))

    # CP9 -- enrollment is public by design (the link is the credential), and still
    # refuses a link it was not given.
    r = call("POST", "/api/devices/enroll", json={"token": "no-such-token"})
    rec("CP9", r.status_code == 400,
        "enrolling without a valid link is refused on its own merits, not by the guard (%d)"
        % r.status_code)

    # CP10 -- no interactive docs, no schema. It is a map of the surface.
    docs = [p for p in ("/docs", "/redoc", "/openapi.json") if call("GET", p).status_code == 200]
    rec("CP10", not docs, "no docs or schema served (%s)" % (docs if docs else "none"))

    # CP11 -- the refusal says nothing useful. A 401 that explains which class a route
    # is in, or whether the path exists, is a map drawn for whoever is probing.
    a = call("POST", "/api/alerts/break-glass", json={})
    b = call("GET", "/api/caregiver/context")
    rec("CP11", a.status_code in (401, 403) and a.text == b.text,
        "refusals are identical across routes (%s)" % json.dumps(a.text[:60]))

    # CP12 -- the token is compared, not merely present. An empty or prefix value must
    # not pass; a truncated token is the classic near-miss.
    tries = [("", 401), (cpauth.SERVICE_TOKEN[:-1], 401), (cpauth.SERVICE_TOKEN + "x", 401)]
    wrong = [t for t, want in tries
             if call("GET", "/api/users/resolve-identity?identity=x",
                     headers={"X-Lukas-Service": t}).status_code != want]
    rec("CP12", not wrong, "empty, truncated and extended tokens are all refused")

    print("\n%d checked, %d failed%s" % (12, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(main())
