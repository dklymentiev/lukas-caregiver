#!/usr/bin/env python3
"""Acceptance criteria for the erase path. Runs INSIDE the control plane.

WHY THIS FILE EXISTS: "Delete ALL of her data" unlinked the memory document and
stopped. Her verbatim transcripts and every message she sent or received stayed in
cp.db, while the endpoint returned {"erased": true} and wrote an audit row saying so.
Nothing in the suite asserted anything about those two stores after an erase, which
is how it survived. Every check below queries the store itself -- a check that
believes the response would have passed against the broken version.
"""
import os
import sys
import uuid

sys.path.insert(0, "/app")
import admin      # noqa: E402
import httpx      # noqa: E402
import memory     # noqa: E402
import registry   # noqa: E402

BASE = "http://127.0.0.1:8000"
SVC = {"X-Lukas-Service": os.environ.get("LUKAS_SERVICE_TOKEN", "")}
_fails = []


def rec(cid, ok, detail=""):
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def build():
    """A recipient with one of everything her words can end up in."""
    email = "erase-crit-%s@example.invalid" % uuid.uuid4().hex[:6]
    fid = "erase-crit-" + uuid.uuid4().hex[:6]
    con = registry._db()
    con.execute("INSERT INTO family (family_id,name,status,created_at) VALUES (?,?,?,?)",
                (fid, "Erase Criteria", "active", registry.now_iso()))
    con.execute("INSERT INTO person (family_id,name,is_care_recipient,is_caregiver,relation,"
                "google_email,status,created_at) VALUES (?,?,0,1,?,?,?,?)",
                (fid, "Son", "", email, "active", registry.now_iso()))
    con.commit()
    con.close()
    cg = registry.caregiver_person_in_family(email, fid)
    rec_p = registry.add_recipient(fid, "Gran", "grandmother", "ru")
    rid, ruid = rec_p["id"], rec_p["voice_uid"]

    httpx.post(BASE + "/api/messages/record-voice", headers=SVC, timeout=10,
               json={"identity": ruid, "session_id": "erase-crit-" + ruid[:8], "agent": "lukas",
                     "turns": [{"role": "user", "text": "I slept badly"},
                               {"role": "assistant", "text": "sorry to hear that"}]})
    memory.blob_put(memory.guid_for_uid(ruid), {"profile": {"health": "sleeps badly"}, "queue": []})
    httpx.post(BASE + "/api/family/message", headers=SVC, timeout=10,
               json={"voice_uid": ruid, "to": "Son", "text": "tell my son I sleep badly"})
    httpx.post(BASE + "/api/caregiver/announce", headers=SVC, timeout=10,
               json={"voice_uid": cg["voice_uid"], "to": "Gran", "text": "coming on wednesday"})
    return email, fid, rid, ruid, cg


def counts(rid, ruid):
    con = registry._db()
    t = con.execute("SELECT COUNT(*) FROM voice_turns WHERE identity=?", (ruid,)).fetchone()[0]
    m = con.execute("SELECT COUNT(*) FROM message WHERE from_person_id=? OR to_person_id=?",
                    (rid, rid)).fetchone()[0]
    con.close()
    return t, m, bool(memory.blob_get(memory.guid_for_uid(ruid)))


def teardown(fid, rid, ruid, cg):
    con = registry._db()
    con.execute("DELETE FROM voice_turns WHERE identity=?", (ruid,))
    con.execute("DELETE FROM message WHERE from_person_id IN (?,?) OR to_person_id IN (?,?)",
                (rid, cg["id"], rid, cg["id"]))
    con.execute("DELETE FROM person WHERE family_id=?", (fid,))
    con.execute("DELETE FROM family WHERE family_id=?", (fid,))
    con.execute("DELETE FROM events WHERE actor=?", ("recipient:%s" % ruid,))
    con.commit()
    con.close()


def main():
    email, fid, rid, ruid, cg = build()
    try:
        t0, m0, mem0 = counts(rid, ruid)
        rec("ER1", t0 >= 2 and m0 >= 2 and mem0,
            "the probe really has something to lose (turns=%d messages=%d memory=%s)" % (t0, m0, mem0))

        c = httpx.Client(base_url=BASE, timeout=15,
                         cookies={"lukas_admin": admin._session.dumps({"email": email})})
        r = c.request("DELETE", "/admin/api/recipients/%s/data" % rid)
        body = r.json() if r.status_code == 200 else {}
        t1, m1, mem1 = counts(rid, ruid)

        rec("ER2", t1 == 0, "no verbatim transcript survives the erase (%d left)" % t1)
        rec("ER3", m1 == 0, "no message survives it, in either direction (%d left)" % m1)
        rec("ER4", not mem1, "the memory document is gone")
        rec("ER5", bool(body.get("erased")) and t1 == 0 and m1 == 0 and not mem1,
            "the reported result matches the stores (said %s)" % body.get("erased"))

        con = registry._db()
        ev = con.execute("SELECT payload FROM events WHERE actor=? AND event_type='data_erased' "
                         "ORDER BY id DESC LIMIT 1", ("recipient:%s" % ruid,)).fetchone()
        con.close()
        payload = ev["payload"] if ev else ""
        rec("ER6", ev is not None and '"turns"' in payload and '"messages"' in payload,
            "the audit row records what was removed, counted, not just that it ran")
        # The words themselves must never be in the audit trail: events outlive the
        # deletion they record, so anything quoted there survives the erase.
        rec("ER7", "sleep badly" not in payload and "wednesday" not in payload,
            "the audit row quotes none of her words")

        # A second press must not report success off a stale assumption.
        r2 = c.request("DELETE", "/admin/api/recipients/%s/data" % rid)
        rec("ER8", r2.status_code == 200,
            "erasing twice is not an error (%s)" % r2.status_code)
    finally:
        teardown(fid, rid, ruid, cg)

    print("\n%d checked, %d failed%s" % (8, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(main())
