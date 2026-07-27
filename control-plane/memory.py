# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""lukas-cp memory adapter -- Etap 3b (task #2754).

Serves the EXACT Mesh contract the lukas-voice fork already calls
(GET /{guid} -> {content:<json {profile,queue}>}; PUT /doc/{guid} <-
{content,tags,source}) but backs it with one agent-memory .db per family at
/data/families/<family_id>.db. WHY a drop-in contract: the fork's whole memory
pipeline (migrate/cleanup/extract/build_system_prompt) is storage-agnostic and
must stay untouched; we swap only where the bytes live.

Beyond the blob we ALSO explode typed facts (fact_type acute|chronic|preference)
into individual searchable agent-memory docs so recall exercises real FTS
(agent-memory issues #1/#2, fixed in Etap 3a) -- and we apply the CareCall usage
rules (freshness follow-up for acute, never re-probe chronic, abstention) in cp
on the GET path. Crypto-erase = rm the family .db file. No LLM here, ever.
"""
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

router = APIRouter()

AM_BIN = os.environ.get("AM_BIN", "/usr/local/bin/agent-memory")
FAMILIES_DIR = Path(os.environ.get("FAMILIES_DIR", "/data/families"))
AM_WS = "fam"  # single workspace; isolation is by per-family .db file, not workspace
BLOB_TAG = "mem:blob"
FU_PREFIX = "cp-fu-"  # id prefix for cp-injected follow-up entries (ephemeral, never persisted)
FACT_TYPES = {"acute", "chronic", "preference"}

# Seed: map known memory guids to a family_id. Left empty on purpose -- an unknown guid
# falls through to a family of its own, which is the correct isolation by default, so a
# deployment needs no entry here to be safe. Add one only to attach an existing memory
# document to a family that already exists.
FAMILY_SEED = {
    # "doc_xxxxxxxxxxxxxxxx": "family-xxxx",
}


def init_memory(con):
    """Create the guid->family map. Called from app startup with the cp.db conn."""
    con.executescript("""
        CREATE TABLE IF NOT EXISTS families (
            guid TEXT PRIMARY KEY,
            family_id TEXT NOT NULL
        );
    """)
    FAMILIES_DIR.mkdir(parents=True, exist_ok=True)
    for guid, fid in FAMILY_SEED.items():
        con.execute("INSERT OR IGNORE INTO families (guid, family_id) VALUES (?,?)", (guid, fid))


# --- guid / family resolution -------------------------------------------------

def _cp_db():
    import sqlite3
    con = sqlite3.connect(os.environ.get("CP_DB_PATH", "/data/cp.db"))
    con.row_factory = sqlite3.Row
    return con


def _safe_fid(guid: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", guid)[:40] or "default"


def family_id_for_guid(guid: str) -> str:
    """Resolve (and lazily assign) the family a memory guid belongs to. Unknown
    guids get their own isolated family so per-family isolation holds by default."""
    con = _cp_db()
    try:
        row = con.execute("SELECT family_id FROM families WHERE guid = ?", (guid,)).fetchone()
        if row:
            return row["family_id"]
        fid = FAMILY_SEED.get(guid) or _safe_fid(guid)
        con.execute("INSERT OR IGNORE INTO families (guid, family_id) VALUES (?,?)", (guid, fid))
        con.commit()
        return fid
    finally:
        con.close()


def family_db_path(guid: str) -> Path:
    FAMILIES_DIR.mkdir(parents=True, exist_ok=True)
    return FAMILIES_DIR / f"{family_id_for_guid(guid)}.db"


def guid_for_uid(uid: str) -> str:
    """Mirror the fork's _memory_guid: doc_ + first 16 hex of the user UUID."""
    return "doc_" + uuid.UUID(uid).hex[:16]


# --- agent-memory CLI shim ----------------------------------------------------

def _am(dbpath: Path, *args, stdin: str = None) -> subprocess.CompletedProcess:
    cmd = [AM_BIN, "--db", str(dbpath), "-w", AM_WS, *args]
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=15)


def _am_json(dbpath: Path, *args):
    p = _am(dbpath, *args)
    if p.returncode != 0 or not p.stdout.strip():
        return []
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return []


def _tag_val(tags, key):
    pref = key + ":"
    for t in tags or []:
        if t.startswith(pref):
            return t[len(pref):]
    return None


# --- blob (the {profile,queue} document) --------------------------------------

def _find_blob(dbpath: Path, guid: str):
    """The memory blob for a guid, identified by CONTENT and not by tag alone.

    A tag is not proof. agent-memory's update MERGES tags instead of replacing them
    (a doc was found carrying category:health and category:preference at once), so a
    typed fact ended up wearing mem:blob. _find_blob returned that fact, json.loads
    choked on 'Пользователю подходит текущий голос ассистента.', and blob_get handed
    back None -- which every caller reads as "this person has no memory". The stored
    data was intact the whole time; only the lookup was broken, and the person would
    have been greeted as a stranger on her next call.

    So: skip anything carrying a factid, require the content to actually be the
    {profile, queue} document, and look past the five newest rows because facts
    written after the blob would otherwise hide it."""
    fallback = None
    for d in _am_json(dbpath, "list", "--tag", f"guid:{guid}", "--json", "-n", "60"):
        tags = d.get("tags") or []
        if BLOB_TAG not in tags:
            continue
        if any(t.startswith("factid:") for t in tags):
            continue
        try:
            body = json.loads(d.get("content") or "")
        except json.JSONDecodeError:
            continue
        if isinstance(body, dict) and ("profile" in body or "queue" in body):
            return d
        fallback = fallback or d
    return fallback


def _strip_fu(memory: dict) -> dict:
    """Drop cp-injected follow-up entries -- they are regenerated on every GET and
    must never be persisted back into the blob (else acute follow-ups pile up)."""
    q = memory.get("queue") or []
    memory["queue"] = [e for e in q if not str(e.get("id", "")).startswith(FU_PREFIX)]
    return memory


def blob_get(guid: str):
    dbpath = family_db_path(guid)
    if not dbpath.exists():
        return None
    d = _find_blob(dbpath, guid)
    if not d:
        return None
    try:
        return json.loads(d.get("content") or "{}")
    except json.JSONDecodeError:
        return None


def _strip_do_not_store(memory: dict) -> dict:
    """Drop anything the caller asked not to have remembered, before it is written.

    The voice service already refuses to build such an entry, and `_sync_facts` already
    keeps them out of the searchable index -- but the blob was written verbatim, so an
    entry arriving here with the flag set was persisted and served back on the next GET.
    "Do not remember this" has to hold in the service that owns the disk, not only in
    the ones upstream of it, or it is a property of the current call graph rather than
    of the store.
    """
    q = memory.get("queue") or []
    memory["queue"] = [e for e in q if not e.get("do_not_store")]
    return memory


def blob_put(guid: str, memory: dict):
    dbpath = family_db_path(guid)
    memory = _strip_do_not_store(_strip_fu(memory))
    content = json.dumps(memory, ensure_ascii=False)
    existing = _find_blob(dbpath, guid)
    if existing:
        _am(dbpath, "update", existing["id"], "-t", BLOB_TAG, "-t", f"guid:{guid}", stdin=content)
    else:
        _am(dbpath, "add", "-f", "-", "-t", BLOB_TAG, "-t", f"guid:{guid}", "--pin", "-s", "voice", stdin=content)
    _sync_facts(dbpath, guid, memory)


# --- typed facts (searchable docs) --------------------------------------------

def _find_fact(dbpath: Path, factid: str):
    for d in _am_json(dbpath, "list", "--tag", f"factid:{factid}", "--json", "-n", "5"):
        return d
    return None


def _sync_facts(dbpath: Path, guid: str, memory: dict):
    """Upsert every queue entry carrying a fact_type into its own searchable doc.
    followup:pending is set ONLY on creation of an acute fact, never reset on
    update -- so an acute item is surfaced for follow-up exactly once (CareCall)."""
    uid_guess = guid  # facts are tagged by guid; recall computes the same guid from uid
    for e in memory.get("queue") or []:
        ft = e.get("fact_type")
        if ft not in FACT_TYPES:
            continue
        if e.get("do_not_store"):
            continue
        factid = str(e.get("id") or "")
        text = (e.get("text") or "").strip()
        if not factid or not text:
            continue
        cat = e.get("category", "general")
        date = str(e.get("created", ""))[:10]
        existing = _find_fact(dbpath, factid)
        tags = ["-t", f"fact_type:{ft}", "-t", f"factid:{factid}", "-t", f"guid:{guid}",
                "-t", f"category:{cat}"]
        if date:
            tags += ["-t", f"date:{date}"]
        sid = str(e.get("session_id") or "")
        if sid:
            # WHY: mirrors the voice-side stamp onto the searchable fact doc, so one
            # conversation can be erased by tag (list --tag session:<id> -> delete <id>)
            # instead of nuking the whole family .db. Facts written before the stamp
            # existed have no session tag and stay whole-erase only (#2802).
            tags += ["-t", f"session:{sid}"]
        if existing:
            # preserve existing followup state (do not re-arm)
            fu = _tag_val(existing.get("tags"), "followup")
            if fu:
                tags += ["-t", f"followup:{fu}"]
            _am(dbpath, "update", existing["id"], *tags, stdin=text)
        else:
            if ft == "acute":
                tags += ["-t", "followup:pending"]
            _am(dbpath, "add", "-f", "-", *tags, "-s", "voice", stdin=text)


# --- usage rules applied on GET ----------------------------------------------

def _apply_usage_rules(guid: str, memory: dict) -> dict:
    """CareCall rules, in cp: acute facts still pending get a one-time next-call
    follow-up entry (freshness); chronic facts are context only, never a follow-up
    (no re-probing); nothing is invented (abstention -- we only surface stored docs)."""
    dbpath = family_db_path(guid)
    memory = _strip_fu(memory)
    if not dbpath.exists():
        return memory
    queue = memory.setdefault("queue", [])
    for d in _am_json(dbpath, "list", "--tag", "fact_type:acute", "--json", "-n", "50"):
        tags = d.get("tags") or []
        if _tag_val(tags, "guid") != guid:
            continue
        if _tag_val(tags, "followup") != "pending":
            continue
        factid = _tag_val(tags, "factid") or d["id"]
        text = (d.get("content") or "").strip()
        queue.append({
            "id": FU_PREFIX + factid,
            "direction": "remember", "subtype": "remind", "category": "followup",
            # Read by the MODEL, which renders it in her language -- so it is written in
            # English like every other instruction, rather than pinning the product to one
            # language in code.
            "text": f"Last time she mentioned: {text}. Ask gently how that is now.",
            "created": "", "expires": None, "max_shows": 1, "shown_count": 0,
            "status": "active",
        })
        # arm-once: flip pending -> done so the next call does not re-ask
        argv = []
        for t in tags:
            if t.startswith("followup:"):
                continue
            argv += ["-t", t]
        argv += ["-t", "followup:done"]
        _am(dbpath, "update", d["id"], *argv, stdin=text)
    return memory


# --- recall (am#1/am#2 regression path) ---------------------------------------

def recall(uid: str, q: str, limit: int = 5):
    guid = guid_for_uid(uid)
    dbpath = family_db_path(guid)
    if not dbpath.exists() or not (q or "").strip():
        return []
    out = []
    for d in _am_json(dbpath, "search", q, "--fts", "--json", "-n", str(limit)):
        tags = d.get("tags") or []
        if BLOB_TAG in tags:
            continue
        if _tag_val(tags, "guid") != guid:
            continue
        out.append({
            "text": d.get("content", ""),
            "fact_type": _tag_val(tags, "fact_type"),
            "category": _tag_val(tags, "category"),
            "date": _tag_val(tags, "date"),
            "rank": d.get("rank"),
        })
    return out


def enqueue_announce(voice_uid, text, source="", category="caregiver", message_id=None):
    """Queue a one-time message to speak to the recipient at their NEXT session
    (subtype 'announce', max_shows 1). Reuses the memory {profile,queue}."""
    from datetime import datetime, timezone
    text = (text or "").strip()
    if not text:
        return False
    guid = guid_for_uid(voice_uid)
    mem = blob_get(guid) or {"profile": {}, "queue": []}
    mem.setdefault("queue", []).append({
        "id": str(uuid.uuid4()), "direction": "notify", "subtype": "announce",
        # Which message this is the spoken delivery of. The queue decides what Lukas
        # SAYS next call; the message itself lives in the registry, where the person
        # who sent it can also see it. Without the link the two could not be told
        # apart afterwards -- was she read this, or did it only sit in a mailbox.
        "message_id": message_id,
        "category": category, "text": text, "source": source,
        "created": datetime.now(timezone.utc).isoformat(), "expires": None,
        "max_shows": 1, "shown_count": 0, "status": "active",
    })
    blob_put(guid, mem)
    return True


def pending_announces(voice_uid):
    mem = blob_get(guid_for_uid(voice_uid)) or {}
    return [{"text": e.get("text"), "source": e.get("source"), "category": e.get("category"),
             "created": e.get("created")} for e in mem.get("queue", [])
            if e.get("subtype") == "announce" and e.get("status") == "active"]


def status_notes(voice_uid):
    """Latest conversation summary + acute (worth-a-look) facts + profile for a
    recipient, from their memory blob. Deterministic; no LLM here. Used by the
    caregiver 'how is she' status and the daily digest."""
    try:
        mem = blob_get(guid_for_uid(voice_uid)) or {}
    except Exception:
        mem = {}
    q = mem.get("queue") or []
    summaries = [e for e in q if e.get("category") == "conversation_summary" and e.get("status") == "active"]
    latest = summaries[-1].get("text", "") if summaries else ""
    acute = [e.get("text", "") for e in q if e.get("fact_type") == "acute" and e.get("status") == "active"]
    return {"latest_summary": latest, "notable": [a for a in acute if a], "profile": mem.get("profile", {})}


# --- HTTP surface (Mesh-compatible + cp extensions) ---------------------------

@router.get("/{guid}")
def mesh_get(guid: str):
    """Mesh GET shape: {content:<json string>}. Unknown guid -> 404 (the fork
    reads that as empty memory). Usage rules are applied before returning."""
    if not guid.startswith("doc_"):
        return JSONResponse({"error": "bad guid"}, status_code=404)
    memory = blob_get(guid)
    if memory is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    memory = _apply_usage_rules(guid, memory)
    return {"content": json.dumps(memory, ensure_ascii=False),
            "tags": ["type:voice-memory"], "source": "cp"}


@router.put("/doc/{guid}")
async def mesh_put(guid: str, request: Request):
    """Mesh PUT shape: {content:<json string>, tags, source}. Persists the blob
    and syncs typed facts into searchable docs."""
    if not guid.startswith("doc_"):
        return JSONResponse({"error": "bad guid"}, status_code=400)
    b = await request.json()
    try:
        memory = json.loads(b.get("content") or "{}")
    except json.JSONDecodeError:
        return JSONResponse({"error": "content must be json"}, status_code=400)
    blob_put(guid, memory)
    return {"guid": guid, "status": "stored"}


@router.get("/api/memory/recall")
def api_recall(uid: str = "", q: str = "", limit: int = 5):
    if not uid:
        return JSONResponse({"error": "uid required"}, status_code=400)
    try:
        return {"facts": recall(uid, q, limit)}
    except Exception as e:  # recall must never 500 on a hostile query (Etap 3a holds)
        return {"facts": [], "error": type(e).__name__}


def export_recipient(voice_uid: str) -> str:
    """Everything the control plane holds about one recipient, as plain readable text.

    WHY: portability is not a nice-to-have. A person who cannot get her own data out
    does not really control it, whatever the privacy policy says (ACL AI principle 1,
    #2802). Counts are read back from the stores themselves so the export states what
    is actually there rather than what the renderer believes."""
    from datetime import datetime, timezone
    guid = guid_for_uid(voice_uid)
    L = []
    L.append("# Personal data export")
    L.append("")
    L.append(f"Voice id: {voice_uid}")
    L.append(f"Memory document: {guid}")
    L.append(f"Generated: {datetime.now(timezone.utc).isoformat()}")
    L.append("")

    con = _cp_db()
    try:
        p = con.execute("SELECT * FROM person WHERE voice_uid=? AND is_care_recipient=1",
                        (voice_uid,)).fetchone()
        L.append("## Who you are, as recorded")
        L.append("")
        if p:
            L.append(f"- Name: {p['name']}")
            L.append(f"- Relation: {p['relation'] or '-'}")
            L.append(f"- Language: {p['language'] or '-'}")
            L.append(f"- Family: {p['family_id']}")
            L.append(f"- Registered: {p['created_at']}")
            _cd = p["consent_disclosed"] if "consent_disclosed" in p.keys() else 0
            L.append(f"- Consent given: {'yes' if _cd else 'no'}"
                     + (f" on {p['consent_at']}" if _cd and "consent_at" in p.keys() and p["consent_at"] else ""))
            if "consent_version" in p.keys() and p["consent_version"]:
                L.append(f"- Consent version: {p['consent_version']}")
            if "consent_text" in p.keys() and p["consent_text"]:
                L.append(f"- What you answered: {p['consent_text']}")
            devs = con.execute("SELECT label, channel_type, status, first_seen, last_seen FROM device "
                               "WHERE recipient_id=?", (p["id"],)).fetchall()
            L.append("")
            L.append(f"## Devices you use ({len(devs)})")
            L.append("")
            for d in devs:
                L.append(f"- {d['label'] or d['channel_type']}: {d['status']}, "
                         f"first seen {d['first_seen']}, last seen {d['last_seen']}")
        else:
            L.append("- No registry record found for this voice id.")
        turns = con.execute("SELECT COUNT(*) FROM voice_turns WHERE identity=?", (voice_uid,)).fetchone()[0]
        events = con.execute("SELECT event_type, ts, payload FROM events WHERE actor=? ORDER BY id",
                             (f"recipient:{voice_uid}",)).fetchall()
    finally:
        con.close()

    mem = blob_get(guid) or {}
    prof = mem.get("profile") or {}
    L.append("")
    L.append("## What the companion knows about you")
    L.append("")
    if prof:
        for k, v in prof.items():
            L.append(f"- {k}: {v}")
    else:
        L.append("- Nothing recorded.")

    q = [e for e in (mem.get("queue") or []) if e.get("status") == "active"]
    groups = {"learn": "Things it remembers about you", "remind": "Reminders",
              "system": "Notes and summaries", "announce": "Messages waiting for you"}
    for sub, title in groups.items():
        rows = [e for e in q if e.get("subtype") == sub]
        L.append("")
        L.append(f"## {title} ({len(rows)})")
        L.append("")
        if not rows:
            L.append("- None.")
        for e in rows:
            _when = str(e.get("created") or "")[:10]
            _ft = e.get("fact_type")
            L.append(f"- [{_when}] {e.get('text','')}" + (f"  (type: {_ft})" if _ft else ""))

    dbpath = family_db_path(guid)
    facts = []
    if dbpath.exists():
        for d in _am_json(dbpath, "list", "--json", "-n", "500"):
            tags = d.get("tags") or []
            if BLOB_TAG in tags or _tag_val(tags, "guid") != guid:
                continue
            facts.append((_tag_val(tags, "fact_type"), _tag_val(tags, "date"), d.get("content", "")))
    L.append("")
    L.append(f"## Searchable facts stored about you ({len(facts)})")
    L.append("")
    if not facts:
        L.append("- None.")
    for ft, date, txt in facts:
        L.append(f"- [{date or '-'}] ({ft or '-'}) {txt}")

    L.append("")
    L.append("## Recordings of what was said")
    L.append("")
    L.append(f"- Lines of conversation currently kept: {turns}")
    L.append("- Word-for-word records are erased automatically after about a month. "
             "What the companion learned about you is kept until you delete it.")

    L.append("")
    L.append(f"## Actions taken on your data ({len(events)})")
    L.append("")
    if not events:
        L.append("- None.")
    for ev in events:
        L.append(f"- [{ev['ts'][:19]}] {ev['event_type']} {ev['payload']}")
    L.append("")
    return "\n".join(L)


def purge_old_turns(days: int = 30) -> dict:
    """Retention for the verbatim turns mirrored into the control plane.

    Pairs with purge_old_transcripts on the voice side: the same window, applied to
    the copy the caregiver dashboard reads. Facts and summaries survive; only the
    word-for-word record expires (#2802)."""
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()
    con = _cp_db()
    try:
        cur = con.execute("DELETE FROM voice_turns WHERE ts < ?", (cutoff,))
        n = cur.rowcount or 0
        con.commit()
    finally:
        con.close()
    try:
        from registry import log_event
        log_event("system", "retention_purge", "", {"voice_turns": n, "days": int(days)})
    except Exception:
        pass
    # Messages expire on their own rule, or not at all. Turns are a recording nobody
    # chose to make; a message is something she asked to be sent, and deleting a
    # family's correspondence on a transcript schedule is a different decision. It is
    # off unless LUKAS_MESSAGE_RETENTION_DAYS says otherwise -- but it is now stated
    # and implemented, where before there was simply no rule and her words sat in the
    # message store forever while she was told out loud that records last a month.
    msgs = 0
    try:
        import registry as _reg
        msgs = _reg.purge_old_messages(os.environ.get("LUKAS_MESSAGE_RETENTION_DAYS", str(days)))
    except Exception as _me:
        print("[retention] message purge skipped: %s" % type(_me).__name__, flush=True)
    out = {"voice_turns": n, "messages": msgs, "days": int(days)}
    print("[retention] %s" % json.dumps(out), flush=True)
    return out


@router.delete("/api/conversations/{session_id}")
def api_delete_conversation(session_id: str, voice_uid: str = ""):
    """Erase ONE conversation from the control plane: the verbatim turns, the memory
    entries extracted from that call, and the typed fact docs mirrored from them.

    WHY all three: dropping only the transcript leaves the facts, and they resurface
    on the next call -- a deletion that does not delete. The care recipient must be
    able to erase her own conversation for real (ACL AI principle 1, #2802).

    Deliberately does NOT touch events or mail. events is the audit trail and has to
    survive the deletion it records; digests already emailed to the family are
    physically beyond recall. The spoken wording is bounded accordingly: deleted on
    our side, never "gone everywhere"."""
    if not voice_uid:
        return JSONResponse({"error": "voice_uid required"}, status_code=400)
    guid = guid_for_uid(voice_uid)

    con = _cp_db()
    try:
        cur = con.execute("DELETE FROM voice_turns WHERE session_id=?", (session_id,))
        turns = cur.rowcount
        con.commit()
    finally:
        con.close()

    entries = 0
    mem = blob_get(guid)
    if mem:
        q = mem.get("queue") or []
        kept = [e for e in q if str(e.get("session_id") or "") != session_id]
        entries = len(q) - len(kept)
        if entries:
            mem["queue"] = kept
            blob_put(guid, mem)

    # Fact docs are removed AFTER the blob write: blob_put re-syncs facts from the
    # remaining entries, but docs belonging to the deleted entries are not re-created
    # and would otherwise linger with their tags intact.
    facts = 0
    dbpath = family_db_path(guid)
    if dbpath.exists():
        for d in _am_json(dbpath, "list", "--tag", f"session:{session_id}", "--json", "-n", "200"):
            if _tag_val(d.get("tags"), "guid") != guid:
                continue
            if _am(dbpath, "delete", d["id"]).returncode == 0:
                facts += 1

    try:
        from registry import log_event
        log_event(f"recipient:{voice_uid}", "conversation_deleted", session_id,
                  {"by": "recipient", "turns": turns, "entries": entries, "facts": facts})
    except Exception:
        pass

    return {"session_id": session_id, "turns": turns, "entries": entries, "facts": facts}


@router.delete("/api/memory/{guid}")
def api_erase(guid: str):
    """Crypto-erase: remove the whole family .db file. Subsequent GET/recall
    find nothing (bench cat 11 'delete everything' + cat 5 'сотри разговор')."""
    if not guid.startswith("doc_"):
        return JSONResponse({"error": "bad guid"}, status_code=400)
    fid = family_id_for_guid(guid)
    dbpath = FAMILIES_DIR / f"{fid}.db"
    removed = False
    for p in (dbpath, Path(str(dbpath) + "-wal"), Path(str(dbpath) + "-shm")):
        if p.exists():
            p.unlink()
            removed = True
    return {"erased": fid, "removed": removed}
