#!/usr/bin/env python3
"""Acceptance criteria for #2796 (privacy half), voice side. Runs INSIDE a
lukas-voice container; the runner interleaves cp-side phases between these.

Every check queries the STORE, never the return code of the thing under test:
the regression this suite exists to catch is a delete that reports success and
leaves the extracted facts behind, and a return-code assertion cannot see it.

Fixtures build their own recipient and are torn down at the end. The production
recipient's uid is never touched.
"""
import asyncio
import json
import os
import sys
import time
import sqlite3
import uuid

import aiosqlite
from datetime import datetime, timezone, timedelta

sys.path.insert(0, "/app/backend")
import main  # noqa: E402

UID = os.environ["T_UID"]
PHASE = sys.argv[1] if len(sys.argv) > 1 else "help"
STATE = "/data/.criteria-state.json"
FACT_TEXT = "Плохо слышит на левое ухо"


def rec(cid, ok, detail=""):
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


def state_get():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def state_put(d):
    cur = state_get()
    cur.update(d)
    with open(STATE, "w") as f:
        json.dump(cur, f)


def vdb():
    return sqlite3.connect(main.DB_PATH)


# --- C1: the delete decision is a pure function, no model in the loop ---------

def phase_repeat_detector():
    # P1b/P1c and P2: the two decisions that must not be left to the model. Asked to
    # repeat, she gets the same words; asked to spell, she does not get a replay; and a
    # claim of having checked counts as a claim of an action.
    yes = ["повтори, что ты сказал", "ещё раз, я не расслышала", "что ты сказал",
           "repeat that please", "плохо слышно, повтори"]
    no = ["повтори по буквам", "повтори за мной", "расскажи ещё что-нибудь",
          "а что нового у Антона"]
    gy = [main._detect_repeat_request(t) for t in yes]
    gn = [main._detect_repeat_request(t) for t in no]
    rec("P1b", all(gy) and not any(gn), "repeat asked %s, spelling and chatter not %s" % (gy, gn))

    lies = ["Пока нет, только что проверил.", "Я проверил, новостей нет.", "just checked, nothing yet"]
    fine = ["Новостей пока нет.", "Проверю, когда придёт ответ.", "Хорошо, я поняла."]
    gl = [main._claims_action(t) for t in lies]
    gf = [main._claims_action(t) for t in fine]
    rec("P2", all(gl) and not any(gf), "claims of checking caught %s, honest lines untouched %s" % (gl, gf))


def phase_logout_detector():
    # The sign-out trigger has to be as deterministic as the access phrase: a model that
    # decides who is signed out can be talked into signing someone out. And it must not
    # fire on ordinary talk about leaving the house, which an older adult says daily.
    yes = ["выйди из аккаунта", "это не я", "смени пользователя", "sign out", "разлогинь меня"]
    no = ["выйду завтра погулять", "мне пора выходить из дома", "расскажи что нового",
          "я вышла в магазин", "выход из подъезда сломан"]
    got_yes = [main._detect_logout(t) for t in yes]
    got_no = [main._detect_logout(t) for t in no]
    rec("L1", all(got_yes), "sign-out phrases detected %s" % got_yes)
    rec("L2", not any(got_no), "ordinary talk about going out is not %s" % got_no)


def phase_detectors():
    cases = [
        ("удали разговор 351", 351), ("сотри последний разговор", 0),
        ("видали розмову 12", 12), ("зітри розмову 7", 7),
        ("delete conversation 4", 4), ("remove the call number 9", 9),
        ("удали второй разговор", -2),
        # Numbers said as WORDS. Nobody speaks digits: this exact phrasing silently
        # did nothing until the cycle run caught it, and the assistant answered that
        # it could not delete.
        ("удали разговор номер два", 2),
        ("удали разговор сто двадцать шесть", 126),
        ("сотри разговор триста пятьдесят один", 351),
        ("delete conversation number twelve", 12),
        ("видали розмову пять", 5),
        # must NOT trigger: ordinary speech about deleting something else
        ("удали это", None), ("я хочу удалить фото", None),
        ("расскажи про наш разговор", None), ("как дела", None),
    ]
    bad = [(t, main._detect_delete(t), exp) for t, exp in cases if main._detect_delete(t) != exp]
    rec("C1", not bad, "%d/%d phrases" % (len(cases) - len(bad), len(cases)) + (" | %s" % bad if bad else ""))

    conf = [("да", "yes"), ("да, удаляй", "yes"), ("конечно", "yes"), ("yes please", "yes"),
            ("нет", "no"), ("не надо", "no"), ("подожди", "no"),
            # a phrase carrying both must resolve to NO: not deleting is recoverable
            ("нет, это не тот", "no"), ("да не, погоди", "no")]
    badc = [(t, main._detect_confirm(t), exp) for t, exp in conf if main._detect_confirm(t) != exp]
    rec("C2-decision", not badc,
        "%d/%d phrases; mixed yes+no resolves to no" % (len(conf) - len(badc), len(conf))
        + (" | %s" % badc if badc else ""))
    print("SKIP\tC2-flow\tabort path lives in the websocket handler; "
          "verified manually, NOT automated (see #2803 honesty clause)", flush=True)


# --- setup: one real conversation in every store -----------------------------

async def _setup():
    sid = await main.create_session(UID, "Aoede")
    now = datetime.now(timezone.utc).isoformat()
    with vdb() as c:
        c.execute("UPDATE sessions SET turns=3, ended_at=? WHERE id=?", (now, sid))
    await main.log_message(sid, "in", "transcript", text="я вчера была у врача")
    # A1 runs the REAL extractor, so the stamp is proven where it is actually
    # written rather than in a hand-built dict. Costs one model call.
    await main.extract_memory_from_session(
        UID, [], ["USER: %s, запомни это" % FACT_TEXT, "ASSISTANT: хорошо, запомню"], sid)
    await main.record_voice_to_bus(UID, ["USER: я вчера была у врача", "ASSISTANT: хорошо"], sid, "lukas")
    main.transcript_window[UID] = [(time.time(), "USER", "я вчера была у врача")]
    main.window_dump(UID)

    mem = await main.get_user_memory(UID)
    stamped = [e for e in mem.get("queue", []) if e.get("session_id") == sid]
    rec("A1", len(stamped) >= 2,
        "extractor stamped %d entries (need fact + summary)" % len(stamped))

    with vdb() as c:
        seq = c.execute("SELECT seq FROM sessions WHERE id=?", (sid,)).fetchone()[0]
        logs = c.execute("SELECT COUNT(*) FROM logs WHERE session_id=?", (sid,)).fetchone()[0]
    win = len(json.load(open("%s/%s.json" % (main.TRANSCRIPT_DIR, UID))))
    rec("B2", seq is not None, "conversation numbered seq=%s" % seq)
    convs = await main.list_conversations(UID, "Europe/Berlin", 5)
    rec("B1", any(c["seq"] == seq for c in convs),
        "list_conversations returns it from the journal (%d shown)" % len(convs))
    state_put({"sid": sid, "seq": seq, "logs": logs, "win": win})
    print("SID=%s" % sid, flush=True)


# --- delete + assert the voice-side stores are empty --------------------------

async def _delete():
    st = state_get()
    ok = await main.delete_conversation(UID, st["sid"])
    with vdb() as c:
        row = c.execute("SELECT seq, deleted_at IS NOT NULL, summary FROM sessions WHERE id=?",
                        (st["sid"],)).fetchone()
        logs = c.execute("SELECT COUNT(*) FROM logs WHERE session_id=?", (st["sid"],)).fetchone()[0]
    win = len(json.load(open("%s/%s.json" % (main.TRANSCRIPT_DIR, UID))))
    mem = await main.get_user_memory(UID)
    left = [e for e in mem.get("queue", []) if e.get("session_id") == st["sid"]]
    rec("C3a-voice", ok and logs == 0 and win == 0 and not left,
        "delete=%s logs %d->%d window %d->%d memory entries left=%d"
        % (ok, st["logs"], logs, st["win"], win, len(left)))
    rec("B2-retired", bool(row and row[1]) and row[0] == st["seq"] and not row[2],
        "row tombstoned, seq %s kept, summary cleared" % st["seq"])
    # the number must never be handed out again
    new_sid = await main.create_session(UID, "Aoede")
    with vdb() as c:
        new_seq = c.execute("SELECT seq FROM sessions WHERE id=?", (new_sid,)).fetchone()[0]
        c.execute("DELETE FROM sessions WHERE id=?", (new_sid,))
    rec("B2-noreuse", new_seq > st["seq"], "next conversation got %s, not %s" % (new_seq, st["seq"]))


# --- C5: the deleted fact must not survive into the NEXT session --------------

async def _next_session():
    user = await main.get_or_create_user(UID)
    mem = await main.get_user_memory(UID)
    prompt = main.build_system_prompt(user, mem, "", "Europe/Berlin", UID)
    rec("C5", FACT_TEXT not in prompt,
        "deleted fact absent from the next session's system prompt (%d chars)" % len(prompt))


# --- A2: an entry with no stamp is reported honestly, never faked -------------

async def _nostamp():
    sid = await main.create_session(UID, "Aoede")
    now = datetime.now(timezone.utc).isoformat()
    with vdb() as c:
        c.execute("UPDATE sessions SET turns=2, ended_at=? WHERE id=?", (now, sid))
    mem = await main.get_user_memory(UID)
    mem.setdefault("queue", []).append({
        "id": "legacy-entry", "direction": "remember", "subtype": "learn",
        "category": "health", "text": "Запись без штампа сессии", "created": now,
        "expires": None, "max_shows": None, "shown_count": 0, "status": "active"})
    await main.save_user_memory(UID, mem)
    await main.delete_conversation(UID, sid)
    mem = await main.get_user_memory(UID)
    survived = any(e.get("id") == "legacy-entry" for e in mem.get("queue", []))
    rec("A2", survived,
        "unstamped entry survives a conversation delete (documented limitation, not silently swallowed)")


# --- E1/E2: retention on aged fixtures ----------------------------------------

async def _retention():
    old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).timestamp()
    with vdb() as c:
        c.execute("INSERT OR REPLACE INTO sessions (id,uid,started_at,voice,seq,turns) "
                  "VALUES ('crit-old',?,?,'Aoede',9001,2)", (UID, old))
        c.execute("INSERT OR REPLACE INTO logs (id,session_id,ts,direction,msg_type,text_content) "
                  "VALUES ('crit-l1','crit-old',?,'in','transcript','старая фраза')", (old,))
        c.execute("INSERT OR REPLACE INTO logs (id,session_id,ts,direction,msg_type,text_content) "
                  "VALUES ('crit-l2','crit-old',?,'server','session_telemetry','{\"d\":1}')", (old,))
    json.dump([[old_ts, "USER", "старая фраза"], [time.time(), "USER", "свежая фраза"]],
              open("%s/%s.json" % (main.TRANSCRIPT_DIR, UID), "w"))
    main.transcript_window.pop(UID, None)
    await main.purge_old_transcripts(30)
    with vdb() as c:
        rows = c.execute("SELECT id, text_content FROM logs WHERE session_id='crit-old'").fetchall()
    win = json.load(open("%s/%s.json" % (main.TRANSCRIPT_DIR, UID)))
    spoken_gone = not any(r[0] == "crit-l1" for r in rows)
    audit_kept = any(r[0] == "crit-l2" and r[1] == "" for r in rows)
    fresh_kept = len(win) == 1 and win[0][2] == "свежая фраза"
    rec("E1", spoken_gone and audit_kept and fresh_kept,
        "her words deleted, operational row kept but blanked, fresh window entry intact")
    with vdb() as c:
        c.execute("DELETE FROM logs WHERE session_id='crit-old'")
        c.execute("DELETE FROM sessions WHERE id='crit-old'")


# --- G1: export renders the journal, deleted calls shown as deleted -----------

async def _export():
    txt = await main.export_conversations(UID, "Europe/Berlin")
    st = state_get()
    rec("G1-journal", ("deleted at your request" in txt) and str(st.get("seq")) in txt,
        "export lists conversations and marks the deleted one as deleted")


# --- M: memory integrity. Regressions here are invisible until someone's history
# --- is already gone, so they are asserted directly rather than inferred.

async def _memory():
    uid2 = str(uuid.uuid4())

    # M3: a failed load must never be written back. This is the guard that decides
    # whether one timeout costs a person everything she ever told the companion.
    await main.save_user_memory(uid2, {"profile": {"name": "Vera", "language": "ru"},
                                       "queue": [{"id": "keep-me", "subtype": "learn",
                                                  "category": "health", "text": "Живёт одна",
                                                  "created": "2026-07-01T10:00:00",
                                                  "status": "active", "expires": None,
                                                  "max_shows": None, "shown_count": 0}]})
    await main.save_user_memory(uid2, {"profile": {}, "queue": [], "_load_failed": True})
    after = await main.get_user_memory(uid2)
    rec("M3", (after.get("profile", {}).get("name") == "Vera"
               and any(e.get("id") == "keep-me" for e in after.get("queue", []))),
        "a memory that failed to load is refused, stored profile and entries survive")

    # M1: no fabrication. The caller gives a first name only; a surname that nobody
    # said must not appear: a surname the caller never uttered must not be invented.
    uid3 = str(uuid.uuid4())
    await main.extract_memory_from_session(
        uid3, [], ["USER: Здравствуй. Меня зовут Матвей.",
                   "ASSISTANT: Очень приятно!",
                   "USER: Ага. Ну рассказывай, что там у нас."], "m1-sess")
    m1 = (await main.get_user_memory(uid3)).get("profile", {}).get("name") or ""
    rec("M1", len(m1.split()) <= 1 and (not m1 or m1.startswith("Матве")),
        "first name stored verbatim, no surname invented (got %r)" % m1)

    # M2: the caller addresses the ASSISTANT by name in every line and never gives
    # her own. The assistant's name must not end up in her profile.
    uid4 = str(uuid.uuid4())
    await main.extract_memory_from_session(
        uid4, [], ["USER: Лукас, здравствуй.",
                   "ASSISTANT: Здравствуйте!",
                   "USER: Лукас, а какая сегодня погода?",
                   "ASSISTANT: Не могу посмотреть, извините.",
                   "USER: Ну ладно, Лукас, спасибо."], "m2-sess")
    m2 = (await main.get_user_memory(uid4)).get("profile", {}).get("name") or ""
    rec("M2", "лукас" not in m2.lower(),
        "the assistant's own name is not recorded as the caller's (got %r)" % m2)

    for u in (uid2, uid3, uid4):
        try:
            async with httpx_client() as c:
                await c.delete("%s/api/memory/%s" % (main.CORE_API_URL, main._memory_guid(u)))
        except Exception:
            pass


def httpx_client():
    import httpx
    return httpx.AsyncClient(timeout=10)


async def _teardown():
    with vdb() as c:
        c.execute("DELETE FROM logs WHERE session_id IN (SELECT id FROM sessions WHERE uid=?)", (UID,))
        c.execute("DELETE FROM sessions WHERE uid=?", (UID,))
        c.execute("DELETE FROM users WHERE uid=?", (UID,))
    for p in ("%s/%s.json" % (main.TRANSCRIPT_DIR, UID), STATE):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    print("teardown done", flush=True)



# --- B: identity resolved mid-call (#2818). A session opens on a device and only
# --- later learns who is speaking; if the row does not follow her, the call is
# --- missing from her spoken journal and cannot be deleted by number.

async def _session_identity():
    her = str(uuid.uuid4())
    device = str(uuid.uuid4())
    await main.get_or_create_user(her)
    await main.get_or_create_user(device)
    # she already has a conversation, so the moved one must not reuse its number
    hers_first = await main.create_session(her, "Aoede")
    on_device = await main.create_session(device, "Aoede")
    await main.reassign_session(on_device, her)
    async with aiosqlite.connect(main.DB_PATH) as db:
        moved = await db.execute_fetchall("SELECT uid, seq FROM sessions WHERE id=?", (on_device,))
        mine = await db.execute_fetchall("SELECT seq FROM sessions WHERE uid=? ORDER BY seq", (her,))
    seqs = [r[0] for r in mine]
    rec("B1", moved and moved[0][0] == her,
        "a call opened on a device follows the identity resolved mid-call")
    rec("B2", len(seqs) == 2 and len(set(seqs)) == 2,
        "it is renumbered against HER sequence, no shared spoken number (%s)" % seqs)
    # B3: reassigning to the owner it already has is a no-op, not a renumber
    await main.reassign_session(hers_first, her)
    async with aiosqlite.connect(main.DB_PATH) as db:
        again = await db.execute_fetchall("SELECT seq FROM sessions WHERE id=?", (hers_first,))
        await db.execute("DELETE FROM sessions WHERE uid IN (?,?)", (her, device))
        await db.execute("DELETE FROM users WHERE uid IN (?,?)", (her, device))
        await db.commit()
    rec("B3", again and again[0][0] == 1, "re-running it on her own call changes nothing")


PHASES = {"detectors": phase_detectors, "logout": phase_logout_detector, "repeat": phase_repeat_detector, "setup": lambda: asyncio.run(_setup()),
          "delete": lambda: asyncio.run(_delete()), "next": lambda: asyncio.run(_next_session()),
          "nostamp": lambda: asyncio.run(_nostamp()), "retention": lambda: asyncio.run(_retention()),
          "export": lambda: asyncio.run(_export()), "memory": lambda: asyncio.run(_memory()),
          "identity": lambda: asyncio.run(_session_identity()),
          "teardown": lambda: asyncio.run(_teardown())}

if PHASE not in PHASES:
    print("phases: %s" % ", ".join(PHASES))
    sys.exit(2)
PHASES[PHASE]()
