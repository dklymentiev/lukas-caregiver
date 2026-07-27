"""A device calling from somewhere it has never been is worth mentioning to its caregiver.

Rewritten for enrollment. The original bound a device by speaking a phrase and then
asserted that a foreign country BLOCKED the shortcut and forced the phrase again. There
is no phrase to fall back to now, so blocking would mean locking out a blind woman on
the strength of a geo lookup -- which is the wrong trade in both directions: a stolen
credential is not stopped by it (the thief simply looks local), and she is stopped by it
every time she travels or her carrier routes her differently.

So the anomaly is informational: it resolves her normally and tells the caregiver who
enrolled the device. What is asserted below is that it notices, that it notifies the
right person, and above all that it never refuses.
"""
import json
import sqlite3
import sys
import uuid

sys.path.insert(0, "/app")
import enroll     # noqa: E402
import registry   # noqa: E402


def rec(cid, ok, detail=""):
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail))


def main():
    fid = registry.new_family("anom-%s" % uuid.uuid4().hex[:6])
    email = "anom-%s@example.invalid" % uuid.uuid4().hex[:6]
    registry.link_caregiver(fid, email, "Probe Caregiver")
    r = registry.add_recipient(fid, "Traveller")
    con = sqlite3.connect("/data/cp.db")
    con.row_factory = sqlite3.Row
    try:
        tok, _info = enroll.issue_token(r["id"], email)
        res, err = enroll.enroll(tok, label="her phone", country="Canada", region="Ontario")
        rec("A1", res is not None and not err, "the device is enrolled in its home country")
        secret = (res or {}).get("secret", "")
        did = (res or {}).get("device_id")
        d = con.execute("SELECT * FROM device WHERE id=?", (did,)).fetchone()
        rec("A1b", d and d["home_country"] == "Canada",
            "home country recorded at enrollment (%s)" % (d["home_country"] if d else None))

        who = enroll.resolve(secret, country="Canada")
        rec("A2", bool(who) and who.get("voice_uid") == r["voice_uid"],
            "resolves normally from the same country")

        who = enroll.resolve(secret, country="Russia")
        rec("A3", bool(who) and who.get("voice_uid") == r["voice_uid"],
            "a different country does NOT refuse her (%s)" % json.dumps(bool(who)))

        ev = con.execute("SELECT payload FROM events WHERE actor=? AND event_type='device_country_anomaly'",
                         ("person:%s" % r["voice_uid"],)).fetchone()
        rec("A3b", ev is not None, "the anomaly is logged")
        rec("A3c", ev is not None and email in (ev["payload"] or ""),
            "and it names the caregiver who enrolled the device, not the family at large")

        who = enroll.resolve(secret)
        rec("A4", bool(who), "no geo at all still resolves (an absent signal is not evidence)")
    finally:
        vu = r["voice_uid"]
        con.execute("DELETE FROM device WHERE recipient_id=?", (r["id"],))
        con.execute("DELETE FROM enroll_token WHERE family_id=?", (fid,))
        con.execute("DELETE FROM events WHERE actor=?", ("person:%s" % vu,))
        con.execute("DELETE FROM person_channel WHERE person_id IN (SELECT id FROM person WHERE family_id=?)", (fid,))
        con.execute("DELETE FROM message WHERE from_person_id IN (SELECT id FROM person WHERE family_id=?) OR to_person_id IN (SELECT id FROM person WHERE family_id=?)", (fid, fid))
        con.execute("DELETE FROM person WHERE family_id=?", (fid,))
        con.execute("DELETE FROM family WHERE family_id=?", (fid,))
        con.commit()


main()
