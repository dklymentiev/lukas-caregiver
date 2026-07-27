#!/usr/bin/env python3
"""Acceptance criteria for #2796 (privacy half), control-plane side. Runs INSIDE
lukas-cp, interleaved with the voice-side phases by the runner.

Same rule as the voice half: assert against the stores. The failure being
guarded against is a delete that clears the transcript and leaves the searchable
facts behind, which only a direct query can see.
"""
import json
import os
import sqlite3
import subprocess
import sys
import uuid

sys.path.insert(0, "/app")
import memory  # noqa: E402
import registry  # noqa: E402

UID = os.environ["T_UID"]
SID = os.environ.get("T_SID", "")
PHASE = sys.argv[1] if len(sys.argv) > 1 else "help"
GUID = memory.guid_for_uid(UID)


def rec(cid, ok, detail=""):
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def cpdb():
    return sqlite3.connect("/data/cp.db")


def facts_for_session(sid):
    dbpath = memory.family_db_path(GUID)
    if not dbpath.exists():
        return []
    return memory._am_json(dbpath, "list", "--tag", "session:%s" % sid, "--json", "-n", "50")


def phase_before():
    turns = cpdb().execute("SELECT COUNT(*) FROM voice_turns WHERE session_id=?", (SID,)).fetchone()[0]
    facts = facts_for_session(SID)
    rec("A1-cp", len(facts) >= 1, "typed fact mirrored with tag session:<id> (%d docs)" % len(facts))
    rec("setup-cp", turns > 0, "%d verbatim turns recorded" % turns)


def phase_after():
    turns = cpdb().execute("SELECT COUNT(*) FROM voice_turns WHERE session_id=?", (SID,)).fetchone()[0]
    facts = facts_for_session(SID)
    blob = memory.blob_get(GUID) or {}
    left = [e for e in (blob.get("queue") or []) if str(e.get("session_id") or "") == SID]
    rec("C3a-cp", turns == 0 and not facts and not left,
        "verbatim turns=%d, fact docs=%d, memory entries=%d" % (turns, len(facts), len(left)))

    ev = cpdb().execute(
        "SELECT payload FROM events WHERE actor=? AND event_type='conversation_deleted' "
        "AND entity_id=?", ("recipient:%s" % UID, SID)).fetchone()
    payload = ev[0] if ev else ""
    # The audit row must record that a deletion happened and must NOT carry the
    # content that was deleted -- accountability without re-exposing her words.
    rec("D1", bool(ev) and "turns" in payload, "audit event written: %s" % payload)
    rec("D2", bool(ev) and "врач" not in payload and "text" not in payload,
        "audit row carries counts only, no conversation content")


def phase_c3b():
    """The sixth store is deliberately NOT purged. Asserting this stops a future
    'tidy-up' from deleting the audit trail in the name of privacy."""
    n = cpdb().execute("SELECT COUNT(*) FROM events WHERE actor=?",
                       ("recipient:%s" % UID,)).fetchone()[0]
    rec("C3b", n > 0, "events survive the deletion they record (%d rows)" % n)


def phase_consent():
    """F2 on a legacy row: consent given under the old wording, no version --
    exactly the production recipient's state before this change."""
    vuid = str(uuid.uuid4())
    con = cpdb()
    con.execute("INSERT INTO family (family_id,name,created_at) VALUES ('crit-fam','t',datetime('now'))")
    con.execute("INSERT INTO person (family_id,name,is_care_recipient,voice_uid,status,created_at,"
                "consent_disclosed,consent_text) VALUES ('crit-fam','Crit',1,?,'active',datetime('now'),"
                "1,'старое согласие')", (vuid,))
    con.commit()
    first = registry.record_consent(vuid, "да, согласна", "v-new")
    again = registry.record_consent(vuid, "ещё раз", "v-new")
    bumped = registry.record_consent(vuid, "новое", "v-newer")
    ok = (first and not first.get("already")) and (again and again.get("already")) \
        and (bumped and not bumped.get("already"))
    rec("F2", ok, "legacy row re-asked once, repeat suppressed, bumped version asks again")
    row = con.execute("SELECT consent_version, consent_text FROM person WHERE voice_uid=?",
                      (vuid,)).fetchone()
    rec("F2-stored", row == ("v-newer", "новое"), "latest answer replaces the old one: %s" % (row,))
    con.execute("DELETE FROM person WHERE voice_uid=?", (vuid,))
    con.execute("DELETE FROM family WHERE family_id='crit-fam'")
    con.commit()


def phase_export():
    txt = memory.export_recipient(UID)
    has = all(s in txt for s in ("# Personal data export", "## What the companion knows about you",
                                 "## Actions taken on your data"))
    rec("G1-cp", has and len(txt) > 400, "export renders every section (%d chars)" % len(txt))


def phase_retention():
    from datetime import datetime, timezone, timedelta
    old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    con = cpdb()
    con.execute("INSERT INTO voice_turns (identity,session_id,agent,role,text,ts) "
                "VALUES (?,'crit-ret','lukas','user','старая фраза',?)", (UID, old))
    con.commit()
    memory.purge_old_turns(30)
    n = cpdb().execute("SELECT COUNT(*) FROM voice_turns WHERE session_id='crit-ret'").fetchone()[0]
    rec("E1-cp", n == 0, "verbatim turn older than the window is gone")


def phase_blob():
    """M4: a typed fact wearing the blob tag must not hide the real memory.

    This is the exact production failure: agent-memory merges tags on update, a fact
    ended up carrying mem:blob, the lookup returned that fact, json.loads choked and
    every caller read 'this person has no memory'. The data was intact the whole
    time. The test poisons a family db the same way and asserts the profile still
    comes back."""
    vuid = str(uuid.uuid4())
    guid = memory.guid_for_uid(vuid)
    memory.blob_put(guid, {"profile": {"name": "Vera", "language": "ru"},
                           "queue": [{"id": "k1", "subtype": "learn", "category": "health",
                                      "text": "Плохо слышит", "created": "2026-07-01T10:00:00",
                                      "status": "active", "expires": None, "max_shows": None,
                                      "shown_count": 0}]})
    dbpath = memory.family_db_path(guid)
    memory._am(dbpath, "add", "-f", "-", "-t", "mem:blob", "-t", "guid:%s" % guid,
               "-t", "fact_type:preference", "-t", "factid:poison-1", "-s", "voice",
               stdin="Пользователю подходит текущий голос ассистента.")
    got = memory.blob_get(guid) or {}
    ok = (got.get("profile", {}).get("name") == "Vera"
          and any(e.get("id") == "k1" for e in got.get("queue", [])))
    rec("M4", ok, "profile survives a fact document carrying the blob tag (got %r)"
        % (got.get("profile") or {}))
    for p in (dbpath, type(dbpath)(str(dbpath) + "-wal"), type(dbpath)(str(dbpath) + "-shm")):
        if p.exists():
            p.unlink()


def phase_teardown():
    con = cpdb()
    con.execute("DELETE FROM voice_turns WHERE identity=?", (UID,))
    con.execute("DELETE FROM events WHERE actor=?", ("recipient:%s" % UID,))
    con.commit()
    dbpath = memory.family_db_path(GUID)
    for p in (dbpath, type(dbpath)(str(dbpath) + "-wal"), type(dbpath)(str(dbpath) + "-shm")):
        if p.exists():
            p.unlink()
    print("teardown done", flush=True)


PHASES = {"before": phase_before, "after": phase_after, "c3b": phase_c3b, "consent": phase_consent,
          "export": phase_export, "retention": phase_retention, "blob": phase_blob,
          "teardown": phase_teardown}

if PHASE not in PHASES:
    print("phases: %s" % ", ".join(PHASES))
    sys.exit(2)
PHASES[PHASE]()
