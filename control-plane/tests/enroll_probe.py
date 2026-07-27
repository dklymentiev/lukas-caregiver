#!/usr/bin/env python3
"""Acceptance criteria DE1-DE34 for device enrollment links (RFC device-enrollment-links).

Runs INSIDE the control-plane container against the live HTTP endpoints, on throwaway
families it creates and removes. Over HTTP rather than by calling the functions,
because the defects this replaces all lived in the path the voice fork actually
reaches, not in the functions read in isolation.

What this file does NOT cover, and where those criteria live instead:
  DE10, DE12, DE16, DE30, DE35  -- cookie attributes, the unenrolled page, the resume
                                   window, headers and a whole call. They are properties
                                   of the voice service; see voice/tests/enroll_ws_probe.py.
  DE29                          -- the production recipient's own two devices. Verified
                                   by the caregiver on the day, not by a probe against
                                   staging.
  DE36                          -- the existing 81 criteria checks, run by their own suite.

Exit status is 1 if any criterion fails, so the nightly suite can gate on it.
"""
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/app")
import httpx      # noqa: E402
import admin      # noqa: E402
import cpauth    # noqa: E402
import enroll     # noqa: E402
import registry   # noqa: E402

CP = "http://127.0.0.1:8000"
# The internal routes are the voice service's, and this probe is standing in for it.
# Enrollment and migration are deliberately public -- the link is the credential --
# so they are called without it, which is itself part of what DE9 and DE26 assert.
SVC = {"X-Lukas-Service": cpauth.SERVICE_TOKEN}
DB = os.environ.get("CP_DB_PATH", "/data/cp.db")
CAP = registry.MAX_TRUSTED_DEVICES

_fails = []
_ran = set()


def rec(cid, ok, detail=""):
    _ran.add(cid)
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def skip(cid, why):
    print("SKIP\t%s\t%s" % (cid, why), flush=True)


def session_cookie(email):
    """A panel session for this caregiver, minted the same way the OAuth callback does."""
    return {"lukas_admin": admin._session.dumps({"email": email})}


def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


class Family:
    """A throwaway family with one caregiver and one care recipient."""

    def __init__(self, tag):
        self.tag = tag
        self.email = "de-%s-%s@example.invalid" % (tag, uuid.uuid4().hex[:6])
        self.fid = registry.new_family("de-probe-%s-%s" % (tag, uuid.uuid4().hex[:6]))
        self.cg_id = registry.link_caregiver(self.fid, self.email, "Probe Caregiver")
        r = registry.add_recipient(self.fid, "Probe Recipient %s" % tag)
        self.rid, self.vuid = r["id"], r["voice_uid"]
        self.cookies = session_cookie(self.email)

    def issue(self, ttl=None, cookies=None, pid=None):
        body = {} if ttl is None else {"ttl_hours": ttl}
        return httpx.post("%s/admin/api/persons/%d/enroll-link" % (CP, pid or self.rid),
                          json=body, cookies=cookies if cookies is not None else self.cookies,
                          timeout=10)

    def cleanup(self):
        con = db()
        con.execute("DELETE FROM device WHERE recipient_id IN (SELECT id FROM person WHERE family_id=?)",
                    (self.fid,))
        con.execute("DELETE FROM enroll_token WHERE family_id=?", (self.fid,))
        con.execute("DELETE FROM person_channel WHERE person_id IN (SELECT id FROM person WHERE family_id=?)",
                    (self.fid,))
        con.execute("DELETE FROM message WHERE from_person_id IN (SELECT id FROM person WHERE family_id=?) OR to_person_id IN (SELECT id FROM person WHERE family_id=?)", (self.fid, self.fid))
        con.execute("DELETE FROM person WHERE family_id=?", (self.fid,))
        con.execute("DELETE FROM family WHERE family_id=?", (self.fid,))
        con.execute("DELETE FROM events WHERE actor IN (?,?)",
                    ("person:%s" % self.vuid, "caregiver:%s" % self.email))
        con.commit()
        con.close()


def token_of(url):
    return url.rstrip("/").rsplit("/", 1)[-1]


def enroll_call(token, label="probe"):
    return httpx.post(CP + "/api/devices/enroll", json={"token": token, "label": label}, timeout=10)


def resolve_call(secret, source=""):
    return httpx.post(CP + "/api/voice/resolve-device",
                      json={"secret": secret, "source": source}, timeout=10, headers=SVC)


# --- the run ------------------------------------------------------------------

def main():
    fam = Family("a")
    other = Family("b")
    made = [fam, other]
    try:
        # --- Enrollment link ---------------------------------------------------
        r = fam.issue()
        ok = r.status_code == 200 and "/enroll/" in (r.json().get("url") or "")
        url = r.json().get("url", "") if ok else ""
        tok = token_of(url)
        con = db()
        rows = con.execute("SELECT * FROM enroll_token WHERE person_id=?", (fam.rid,)).fetchall()
        rec("DE1", ok and len(rows) == 1 and rows[0]["person_id"] == fam.rid
            and rows[0]["issued_by"] == fam.email and rows[0]["used_at"] is None
            and rows[0]["issued_by_person_id"] == fam.cg_id,
            "one token row, bound to the recipient and to the caregiver who issued it")

        # DE2: the raw token must exist nowhere in the database. Sweep every text column
        # of every table rather than only the one we expect it in -- the point is that it
        # was not written down somewhere nobody thought about.
        found_raw = []
        for t in [x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            cols = [c[1] for c in con.execute("PRAGMA table_info(%s)" % t)]
            for c in cols:
                try:
                    n = con.execute("SELECT COUNT(*) FROM %s WHERE CAST(%s AS TEXT) LIKE ?"
                                    % (t, c), ("%" + tok + "%",)).fetchone()[0]
                except sqlite3.Error:
                    continue
                if n:
                    found_raw.append("%s.%s" % (t, c))
        stored_hash = con.execute("SELECT 1 FROM enroll_token WHERE token_hash=?",
                                  (enroll._hash(tok),)).fetchone()
        rec("DE2", not found_raw and bool(stored_hash),
            "only the hash is stored (raw token found in: %s)" % (found_raw or "nowhere"))
        con.close()

        # DE3
        e = enroll_call(tok)
        body = e.json() if e.status_code == 200 else {}
        secret = body.get("secret", "")
        did = body.get("device_id")
        con = db()
        drows = con.execute("SELECT * FROM device WHERE recipient_id=?", (fam.rid,)).fetchall()
        trow = con.execute("SELECT * FROM enroll_token WHERE token_hash=?",
                           (enroll._hash(tok),)).fetchone()
        rec("DE3", e.status_code == 200 and len(drows) == 1 and bool(secret)
            and trow["used_at"] and trow["used_by_device_id"] == did
            and drows[0]["enrolled_by"] == fam.email
            and drows[0]["enrolled_by_person_id"] == fam.cg_id,
            "one device, bound to R and to C, token stamped used")
        con.close()

        # DE4 -- the same link again
        e2 = enroll_call(tok)
        con = db()
        n_dev = con.execute("SELECT COUNT(*) FROM device WHERE recipient_id=?", (fam.rid,)).fetchone()[0]
        con.close()
        rec("DE4", e2.status_code != 200 and n_dev == 1,
            "a spent link creates nothing (status %d, devices %d)" % (e2.status_code, n_dev))

        # DE5 -- expired. Age the row rather than wait three days.
        r5 = fam.issue()
        tok5 = token_of(r5.json()["url"])
        con = db()
        con.execute("UPDATE enroll_token SET expires_at=? WHERE token_hash=?",
                    ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                     enroll._hash(tok5)))
        con.commit()
        con.close()
        e5 = enroll_call(tok5)
        rec("DE5", e5.status_code != 200, "an expired link creates no device")

        # DE6 -- revoked
        r6 = fam.issue()
        tok6 = token_of(r6.json()["url"])
        httpx.post("%s/admin/api/persons/%d/enroll-links/revoke" % (CP, fam.rid),
                   cookies=fam.cookies, timeout=10)
        e6 = enroll_call(tok6)
        rec("DE6", e6.status_code != 200, "a revoked link creates no device")

        # DE7 -- all four failures answer identically, byte for byte
        e_unknown = enroll_call("not-a-real-token-" + uuid.uuid4().hex)
        bodies = {"unknown": (e_unknown.status_code, e_unknown.text),
                  "used": (e2.status_code, e2.text),
                  "expired": (e5.status_code, e5.text),
                  "revoked": (e6.status_code, e6.text)}
        distinct = set(bodies.values())
        rec("DE7", len(distinct) == 1,
            "all four failure modes are indistinguishable (%d distinct responses)" % len(distinct))

        # DE8 -- cross-family issue
        r8 = other.issue(pid=fam.rid)   # caregiver of B asking for a person in A
        rec("DE8", r8.status_code == 403,
            "a caregiver cannot issue a link for another family's recipient (status %d)" % r8.status_code)

        # --- Device credential -------------------------------------------------
        # DE9: nothing the client supplies is accepted as a credential. Try to enroll
        # with a chosen secret, and try to resolve a value we invented.
        chosen = "client-chosen-" + uuid.uuid4().hex
        r9 = httpx.post(CP + "/api/devices/enroll",
                        json={"token": token_of(fam.issue().json()["url"]),
                              "secret": chosen, "label": "probe"}, timeout=10)
        got = r9.json().get("secret") if r9.status_code == 200 else None
        r9b = resolve_call(chosen)
        rec("DE9", bool(got) and got != chosen and r9b.json().get("found") is False,
            "the server picks the credential; a client-supplied one resolves to nobody")
        if r9.status_code == 200:
            enroll.revoke_device(r9.json()["device_id"])

        # DE11
        r11 = resolve_call(secret)
        who = r11.json().get("person") or {}
        rec("DE11", r11.json().get("found") is True and who.get("voice_uid") == fam.vuid,
            "a valid credential resolves to the bound recipient, with no phrase and no header")

        # DE13
        r13 = resolve_call("nonsense-" + uuid.uuid4().hex)
        rec("DE13", r13.json().get("found") is False, "an unknown credential resolves to nobody")

        # DE14 / DE15 -- rotation and the grace window
        fresh = httpx.post(CP + "/api/devices/rotate", json={"secret": secret}, timeout=10,
                           headers=SVC).json()
        new_secret = fresh.get("secret", "")
        old_ok = resolve_call(secret).json().get("found")
        new_ok = resolve_call(new_secret).json().get("found")
        rec("DE14", fresh.get("rotated") is True and new_secret and new_secret != secret
            and old_ok is True and new_ok is True,
            "the secret changes and the previous one still works inside the grace window")

        con = db()
        con.execute("UPDATE device SET prev_valid_until=? WHERE id=?",
                    ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), did))
        con.commit()
        con.close()
        rec("DE15", resolve_call(secret).json().get("found") is False
            and resolve_call(new_secret).json().get("found") is True,
            "past the grace window the previous secret is refused and the current one is not")
        secret = new_secret

        skip("DE10", "cookie attributes -- voice/tests/enroll_ws_probe.py")
        skip("DE12", "the unenrolled page -- voice/tests/enroll_ws_probe.py")
        skip("DE16", "reconnect inside the resume window -- voice/tests/enroll_ws_probe.py")

        # --- Routing -----------------------------------------------------------
        # DE17: the device names its caregiver, so this is a lookup and not a search.
        targets = enroll.notify_target(did)
        rec("DE17", targets == [fam.email],
            "an event on this device notifies exactly the caregiver who enrolled it (%s)" % targets)

        # DE18: that survives the issuer's other memberships changing. Put the same
        # caregiver into a third family, then take them out of it again.
        third = Family("c")
        made.append(third)
        registry.link_caregiver(third.fid, fam.email, "Probe Caregiver")
        t_after_join = enroll.notify_target(did)
        con = db()
        con.execute("UPDATE person SET status='inactive' WHERE family_id=? AND LOWER(google_email)=?",
                    (third.fid, fam.email))
        con.commit()
        con.close()
        t_after_leave = enroll.notify_target(did)
        rec("DE18", t_after_join == [fam.email] and t_after_leave == [fam.email],
            "routing is unchanged by the issuer joining or leaving other families")

        # DE19: the routing path must not scan people. Assert it structurally -- every
        # SELECT against `person` on this path is constrained by a key. A timing test
        # would be a flake; the property we care about is in the SQL.
        src = open("/app/enroll.py", encoding="utf-8").read()
        unscoped = []
        for stmt in re.findall(r'"[^"]*FROM person[^"]*"', src):
            s = stmt.lower()
            if "where" not in s or not any(k in s for k in ("id=?", "family_id=?", "voice_uid=?")):
                unscoped.append(stmt[:70])
        rec("DE19", not unscoped,
            "no unkeyed scan of person on the identity path (%s)" % (unscoped or "none"))

        # DE20: an unenrolled connection is not an event. No mail, no pending device, no
        # notification -- otherwise an anonymous caller can make us write to strangers.
        con = db()
        mail_before = con.execute("SELECT COUNT(*) FROM mail").fetchone()[0]
        dev_before = con.execute("SELECT COUNT(*) FROM device").fetchone()[0]
        ev_before = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        con.close()
        sent = []
        _real_send = admin._send_email
        admin._send_email = lambda to, s_, b_: (sent.append(to), True)[1]
        try:
            for _ in range(3):
                resolve_call("stranger-" + uuid.uuid4().hex, source="")
        finally:
            admin._send_email = _real_send
        con = db()
        mail_after = con.execute("SELECT COUNT(*) FROM mail").fetchone()[0]
        dev_after = con.execute("SELECT COUNT(*) FROM device").fetchone()[0]
        ev_after = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        con.close()
        rec("DE20", not sent and mail_after == mail_before and dev_after == dev_before
            and ev_after == ev_before,
            "no credential -> 0 mail, 0 device rows, 0 events (mail %+d, dev %+d, ev %+d)"
            % (mail_after - mail_before, dev_after - dev_before, ev_after - ev_before))

        # --- Revocation and cap -------------------------------------------------
        # A second device for the same recipient, so revocation can be shown to be local.
        r_b = fam.issue()
        second = None
        if r_b.status_code == 200:
            eb = enroll_call(token_of(r_b.json()["url"]), "second")
            if eb.status_code == 200:
                second = eb.json()

        rv = httpx.post("%s/admin/api/devices/%d/revoke" % (CP, did),
                        cookies=fam.cookies, timeout=10)
        rec("DE21", rv.status_code == 200 and resolve_call(secret).json().get("found") is False,
            "a revoked device fails its next connection")
        rec("DE22", bool(second) and resolve_call(second["secret"]).json().get("found") is True,
            "the recipient's other device is untouched")

        # DE23 -- the cap holds on DEVICES, which is the thing it is there to bound.
        #
        # This used to assert that a second link request was refused, because two
        # outstanding links counted towards the cap. Links now supersede each other, so
        # asking twice is no longer refused -- and the test is written against the
        # property instead of the mechanic: no matter how many links are issued and
        # spent, the number of trusted devices never passes the cap.
        # Devices now: one revoked, one live.
        spent = 0
        for _ in range(CAP + 3):
            rr = fam.issue()
            if rr.status_code != 200:
                break
            er = enroll_call(token_of(rr.json()["url"]), "cap-probe-%d" % spent)
            if er.status_code != 200:
                break
            spent += 1
        con = db()
        live = con.execute("SELECT COUNT(*) FROM device WHERE recipient_id=? AND status='trusted'",
                           (fam.rid,)).fetchone()[0]
        con.close()
        rec("DE23", live <= CAP,
            "trusted devices never pass the cap of %d however many links are spent (%d live after %d)"
            % (CAP, live, spent))

        # DE23b -- and the superseding itself: the link you lost stops working the moment
        # you make a new one, instead of staying live for its whole TTL.
        # Its own family: this spends links and creates devices, and the checks below
        # still need the ones `fam` has.
        sup = Family("sup")
        made.append(sup)
        _old = sup.issue()
        _new = sup.issue()
        _old_dead = (_old.status_code == 200 and _new.status_code == 200
                     and enroll_call(token_of(_old.json()["url"]), "stale").status_code != 200)
        _new_works = _new.status_code == 200 and enroll_call(token_of(_new.json()["url"]), "fresh").status_code == 200
        rec("DE23b", _old_dead and _new_works,
            "a new link withdraws the previous one and itself works (old refused=%s, new accepted=%s)"
            % (_old_dead, _new_works))

        # DE24 / DE25 -- the F8 regression. Signing out destroys the credential; it does
        # not park a row that can be restored past the cap.
        httpx.post("%s/admin/api/persons/%d/enroll-links/revoke" % (CP, fam.rid),
                   cookies=fam.cookies, timeout=10)
        con = db()
        live_before = con.execute("SELECT COUNT(*) FROM device WHERE recipient_id=? AND status='trusted'",
                                  (fam.rid,)).fetchone()[0]
        con.close()
        lo = httpx.post(CP + "/api/devices/logout", json={"secret": second["secret"]}, timeout=10,
                        headers=SVC)
        back = resolve_call(second["secret"]).json().get("found")
        con = db()
        live_after = con.execute("SELECT COUNT(*) FROM device WHERE recipient_id=? AND status='trusted'",
                                 (fam.rid,)).fetchone()[0]
        con.close()
        rec("DE24", lo.json().get("logged_out") is True and back is False
            and live_after == live_before - 1,
            "signing out destroys the credential and cannot be cycled back (%d -> %d live)"
            % (live_before, live_after))

        # DE25 -- and the freed slot is real: a link can be issued again afterwards.
        r25 = fam.issue()
        rec("DE25", r25.status_code == 200,
            "revoking frees a slot, so a replacement link can be issued (status %d)" % r25.status_code)

        # An unauthenticated logout must not be able to sign anybody out. This is the
        # quiet-denial-of-service half of F8: the old endpoint took a bare fingerprint.
        live = enroll_call(token_of(r25.json()["url"]), "third").json()
        lo_bad = httpx.post(CP + "/api/devices/logout",
                            json={"secret": "not-the-right-secret"}, timeout=10, headers=SVC)
        rec("DE24b", lo_bad.json().get("logged_out") is False
            and resolve_call(live["secret"]).json().get("found") is True,
            "a logout without the device's own credential signs nobody out")

        # --- Migration ----------------------------------------------------------
        # A pre-existing trusted device: a fingerprint row with no secret, exactly what
        # the old scheme left behind.
        legacy_fp = "legacy-" + uuid.uuid4().hex
        con = db()
        legacy_id = con.execute(
            "INSERT INTO device (recipient_id, fingerprint, label, channel_type, status, "
            "first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
            (fam.rid, legacy_fp, "her phone", "browser", "trusted",
             registry.now_iso(), registry.now_iso())).lastrowid
        con.commit()
        con.close()
        m = httpx.post(CP + "/api/devices/migrate", json={"fingerprint": legacy_fp}, timeout=10)
        mb = m.json() if m.status_code == 200 else {}
        con = db()
        # By the row we inserted, never by the id in the response: when the window is
        # closed there IS no response body, and looking the row up by `mb["device_id"]`
        # returned None and crashed the probe instead of failing a criterion.
        mrow = con.execute("SELECT * FROM device WHERE id=?", (legacy_id,)).fetchone()
        con.close()

        # What DE26/DE27 assert depends on whether this deployment has opened the
        # window. Closed is the default and the safer state, so it gets checked too
        # rather than being a hole the suite is silent about.
        if enroll.LEGACY_OPEN:
            rec("DE26", m.status_code == 200 and mb.get("secret")
                and resolve_call(mb["secret"]).json().get("found") is True
                and mrow and mrow["status"] == "trusted",
                "a legacy row converts to a server-issued secret in one connection")
            m2 = httpx.post(CP + "/api/devices/migrate", json={"fingerprint": legacy_fp}, timeout=10)
            rec("DE27", m2.status_code != 200 and mrow and (mrow["fingerprint"] or "") == "",
                "the old fingerprint is cleared and no longer resolves to anything")
        else:
            rec("DE26", m.status_code != 200 and not mb.get("secret"),
                "the conversion path is closed unless LEGACY_ENROLL_CUTOFF opens it "
                "(status %s)" % m.status_code)
            rec("DE27", bool(mrow) and (mrow["fingerprint"] or "") == legacy_fp
                and not (mrow["secret_hash"] or ""),
                "a closed window mints nothing: the legacy row is left exactly as it was")

        # DE28 -- after the cutoff the path is closed for anything still unmigrated
        legacy_fp2 = "legacy2-" + uuid.uuid4().hex
        con = db()
        con.execute("INSERT INTO device (recipient_id, fingerprint, label, channel_type, status, "
                    "first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
                    (fam.rid, legacy_fp2, "old tablet", "browser", "trusted",
                     registry.now_iso(), registry.now_iso()))
        con.commit()
        con.close()
        # Open the window explicitly, but with a cutoff that has already passed, so this
        # tests the EXPIRY and not merely the closed-by-default state DE26 now covers.
        _saved, _saved_open = enroll.LEGACY_CUTOFF, enroll.LEGACY_OPEN
        enroll.LEGACY_CUTOFF = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        enroll.LEGACY_OPEN = True
        try:
            res, err = enroll.migrate_legacy(legacy_fp2)
        finally:
            enroll.LEGACY_CUTOFF, enroll.LEGACY_OPEN = _saved, _saved_open
        rec("DE28", res is None and err == "closed",
            "past an explicitly opened cutoff a legacy fingerprint is refused (%s)" % err)
        skip("DE29", "the production recipient's own devices -- verified by her caregiver")

        # --- Regressions that must stay closed ----------------------------------
        skip("DE30", "request headers cannot set identity -- voice/tests/enroll_ws_probe.py")

        # DE31: no utterance authenticates. The bag-of-words matcher took a set
        # intersection, so a long list of ordinary words scored 1.0 against any stored
        # phrase whose words it contained. Build exactly that attack from this family's
        # own person names and assert it admits nobody through the enrollment path.
        bag = " ".join(["red", "blue", "door", "cat", "garden", "sleeps", "the", "in", "on"] * 3)
        r31 = resolve_call(bag)
        also = httpx.post(CP + "/api/devices/enroll", json={"token": bag}, timeout=10)
        rec("DE31", r31.json().get("found") is False and also.status_code != 200,
            "no utterance, of any length, authenticates anyone through this path")

        # DE32: no response anywhere hands out a secret or a fingerprint.
        panel = httpx.get("%s/admin/api/persons/%d/devices" % (CP, fam.rid),
                          cookies=fam.cookies, timeout=10)
        text = panel.text
        leaked = [k for k in ("secret", "fingerprint", "secret_hash") if k in text.lower()]
        rec("DE32", panel.status_code == 200 and not leaked
            and "devices" in panel.json(),
            "the panel returns labels and ids only (leaked keys: %s)" % (leaked or "none"))

        # DE33: a credential from family A never resolves to a person in family B.
        r_other = other.issue()
        o = enroll_call(token_of(r_other.json()["url"]), "other-family").json()
        w = resolve_call(o["secret"]).json().get("person") or {}
        rec("DE33", w.get("family_id") == other.fid and w.get("voice_uid") == other.vuid,
            "a device resolves only inside its own family")

        # DE34: repeated failures from one source are counted and logged -- and do NOT
        # refuse anybody.
        #
        # This criterion used to require the opposite: that past the ceiling a good
        # credential was refused too. That was written as a throttle, and read as one
        # for as long as `source` was assumed to mean something. It does not: it is
        # derived from X-Forwarded-For, which the caller writes. Anyone could put HER
        # address on ten bad guesses and the criterion guaranteed she was then locked
        # out of the only interface she has, repeatably, without ever authenticating.
        # A counter keyed on attacker-supplied input must never gate authentication.
        # It counts, it logs, and a valid credential always resolves.
        source = "probe-%s" % uuid.uuid4().hex[:8]
        for _ in range(enroll.AUTH_FAIL_MAX * 2):
            resolve_call("wrong-" + uuid.uuid4().hex, source=source)
        con = db()
        fails = con.execute("SELECT COUNT(*) FROM device_auth_fail WHERE source=?",
                            (source,)).fetchone()[0]
        ev = con.execute("SELECT COUNT(*) FROM events WHERE actor=? AND event_type='device_auth_throttled'",
                         ("source:%s" % source,)).fetchone()[0]
        con.close()
        # After the counting is read, because a device that proves itself clears it.
        still_in = resolve_call(o["secret"], source=source).json().get("found")
        con = db()
        con.execute("DELETE FROM device_auth_fail WHERE source=?", (source,))
        con.execute("DELETE FROM events WHERE actor=?", ("source:%s" % source,))
        con.commit()
        con.close()
        rec("DE34", still_in is True and fails >= enroll.AUTH_FAIL_MAX and ev >= 1,
            "%d failures from one source are counted (%d) and logged (%d), and a good "
            "credential is still admitted" % (enroll.AUTH_FAIL_MAX * 2, fails, ev))

        skip("DE35", "a whole call end to end -- voice/tests/enroll_ws_probe.py")
        skip("DE36", "the existing 81 criteria checks -- run-criteria-tests.sh")

    finally:
        for f in made:
            f.cleanup()

    print("\n%d checked, %d failed%s" % (len(_ran), len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(main())
