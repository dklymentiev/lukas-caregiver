#!/usr/bin/env python3
"""Criteria for #2774 level 0: asking her family to call her back.

Runs INSIDE lukas-cp against the real endpoint function, with the mail sender captured
rather than stubbed out somewhere else -- the thing being checked IS the wording that
lands in a caregiver's inbox.

The failure this guards against is not a crash. It is an email that reads like an FYI
when a person is asking for you, or one that promises a connection the product cannot
make, leaving her waiting by a phone that will not ring.
"""
import asyncio
import sqlite3
import sys
import uuid

sys.path.insert(0, "/app")
import admin  # noqa: E402
import registry  # noqa: E402

SENT = []


class Req:
    def __init__(self, body):
        self._b = body

    async def json(self):
        return self._b


def rec(cid, ok, detail=""):
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail))


async def main():
    admin._send_email = lambda to, subject, body: (SENT.append((to, subject, body)), True)[1]
    fid = registry.new_family("callback-probe-%s" % uuid.uuid4().hex[:6])
    registry.link_caregiver(fid, "probe-son@example.invalid", "Anton")
    r = registry.add_recipient(fid, "Проба Мама")
    try:
        await admin.family_message(Req({"voice_uid": r["voice_uid"], "to": "Anton",
                                        "text": "соскучилась", "kind": "callback"}))
        await admin.family_message(Req({"voice_uid": r["voice_uid"], "to": "Anton",
                                        "text": "записалась к врачу"}))
        rec("K0", len(SENT) == 2, "both emails built (%d)" % len(SENT))
        cb_subj, cb_body = SENT[0][1], SENT[0][2]
        ms_subj, ms_body = SENT[1][1], SENT[1][2]

        rec("K1", cb_subj != ms_subj,
            "a request to be called does not wear the same subject as a message")
        rec("K2", "call her" in cb_subj.lower() or "call her" in cb_body.lower(),
            "it says plainly that she would like to be called")
        rec("K3", "соскучилась" in cb_body,
            "her own words travel with it")
        low = cb_body.lower()
        rec("K4", ("cannot connect" in low) and not any(
            w in low for w in ("connecting you now", "ringing", "joining you now")),
            "it never implies a ring is happening now")
        rec("K5", "записалась к врачу" in ms_body and "call her" not in ms_subj.lower(),
            "an ordinary message is unchanged by this")
    finally:
        con = sqlite3.connect("/data/cp.db")
        con.execute("DELETE FROM mail WHERE channel='family' AND recipient=?",
                    ("probe-son@example.invalid",))
        con.execute("DELETE FROM person_channel WHERE person_id IN "
                    "(SELECT id FROM person WHERE family_id=?)", (fid,))
        con.execute("DELETE FROM message WHERE from_person_id IN (SELECT id FROM person WHERE family_id=?) OR to_person_id IN (SELECT id FROM person WHERE family_id=?)", (fid, fid))
        con.execute("DELETE FROM person WHERE family_id=?", (fid,))
        con.execute("DELETE FROM family WHERE family_id=?", (fid,))
        con.execute("DELETE FROM events WHERE actor=?", ("recipient:%s" % r["voice_uid"],))
        con.commit()


asyncio.run(main())
