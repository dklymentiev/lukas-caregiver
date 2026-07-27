# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""lukas-cp -- Lukas control plane v0 (Etap 1, task #2751).

Implements exactly the six endpoint shapes the lukas-voice fork consumes
(documented in DOCI lukas/voice-fork-architecture.md), plus an executor-facing
POST /api/events for Etap 2 (Flint). Deterministic plane: no LLM here, ever.
Trust model: enforced in cpauth.py, not assumed. Every route is classified public,
panel (caregiver session) or service (shared secret), and an unclassified one is
refused. The old comment here said "internal docker network only, nothing is exposed via
traefik" -- a sentence, which is not a control.

`Remote-User` no longer decides anything about access. It used to be the identity: a
header the client writes, believed. It now survives on two routes only -- the internal
agent-mail pair below -- as a MAILBOX LABEL, saying which agent's tray to file a message
in, on routes that are already SERVICE-classified and reached only by a caller holding
the service token. Nothing about who may call, whose transcript a session belongs to, or
what a caregiver may read is decided by a header anywhere in this service. Do not grow
that back: if you need a new internal route, authenticate it with the service token and
take the subject from the body, so the header stays a label and never becomes a claim.
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from memory import router as memory_router, init_memory
from registry import router as registry_router, init_registry, resolve_identity_registry
from enroll import router as enroll_router, init_enroll
from admin import router as admin_router
import cpauth

DB_PATH = os.environ.get("CP_DB_PATH", "/data/cp.db")
PERSONA_DIR = Path(__file__).parent / "personas"

# A control plane that cannot tell its own voice service from a stranger has no
# business starting. This is the same failure mode as the signing secret that used to
# fall back to a published literal: a default here would be a default credential.
if not cpauth.SERVICE_TOKEN:
    raise RuntimeError(
        "LUKAS_SERVICE_TOKEN is not set. The control plane refuses to start without it: "
        "every internal route would otherwise be open to whoever can reach the port.")

# No interactive docs and no schema. They are a map of exactly the surface an attacker
# wants, and nobody operating this needs them at runtime.
app = FastAPI(title="lukas-cp", docs_url=None, redoc_url=None, openapi_url=None)


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@app.on_event("startup")
def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS mail (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'internal',
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                event_type TEXT NOT NULL,
                entity_id TEXT DEFAULT '',
                payload TEXT DEFAULT '{}',
                ts TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS voice_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                identity TEXT NOT NULL,
                session_id TEXT,
                agent TEXT,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                ts TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS people (
                identity TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT DEFAULT '',
                is_owner INTEGER DEFAULT 0,
                email TEXT DEFAULT ''
            );
        """)
        # An optional first administrator, from the environment. This used to be a
        # hardcoded row naming a real person and carrying their real email address, so
        # every clone shipped a resolvable identity and published the address. With no
        # configuration no seed row is created at all: a fresh deployment should have
        # nobody in it until somebody is invited.
        _seed_id = os.environ.get("SEED_ADMIN_IDENTITY", "").strip()
        _seed_email = os.environ.get("SEED_ADMIN_EMAIL", "").strip()
        if _seed_id and _seed_email:
            con.execute(
                "INSERT OR IGNORE INTO people (identity, name, role, is_owner, email) VALUES (?,?,?,?,?)",
                (_seed_id, os.environ.get("SEED_ADMIN_NAME", "").strip() or _seed_id,
                 "family-admin", 1, _seed_email))
        # Etap 3b: guid->family map + /data/families for the memory adapter
        init_memory(con)
        init_registry(con)
        # Device enrollment. After init_registry: it adds columns to `device`, which
        # that call creates.
        init_enroll(con)


@app.get("/health")
def health():
    return {"status": "ok", "service": "lukas-cp"}


@app.get("/api/agents/{slug}")
def get_agent(slug: str, body: str = "false"):
    """Persona for the voice front. Files personas/<slug>.core.md and
    personas/<slug>.body.md; 404 keeps the voice fail-soft path honest."""
    core_f = PERSONA_DIR / f"{slug}.core.md"
    body_f = PERSONA_DIR / f"{slug}.body.md"
    if not core_f.exists():
        return JSONResponse({"error": "unknown agent"}, status_code=404)
    resp = {"slug": slug, "specialist_body": core_f.read_text(encoding="utf-8")}
    if body == "true" and body_f.exists():
        resp["body_md"] = body_f.read_text(encoding="utf-8")
    return resp


@app.get("/api/users/resolve-identity")
def resolve_identity(identity: str = ""):
    reg = resolve_identity_registry(identity)  # Etap 5: registry wins, legacy people is fallback
    if reg:
        return reg
    ident = (identity or "").strip().lower()
    with db() as con:
        row = con.execute("SELECT * FROM people WHERE identity = ?", (ident,)).fetchone()
    if not row:
        return {"found": False}
    return {"found": True, "name": row["name"], "role": row["role"],
            "is_owner": bool(row["is_owner"]), "email": row["email"]}


@app.post("/api/messages/send")
async def send_message(request: Request, remote_user: str = Header(default="")):
    b = await request.json()
    to = (b.get("to") or "").strip().lower()
    content = (b.get("body") or "").strip()
    channel = (b.get("channel") or "internal").strip()
    sender = (remote_user or "").strip().lower()
    if not to or not content or not sender:
        return JSONResponse({"error": "to, body and Remote-User required"}, status_code=400)
    with db() as con:
        cur = con.execute(
            "INSERT INTO mail (sender, recipient, channel, content, status, created_at) VALUES (?,?,?,?,?,?)",
            (sender, to, channel, content, "new", now_iso()))
        mid = cur.lastrowid
        con.execute(
            "INSERT INTO events (actor, event_type, entity_id, payload, ts) VALUES (?,?,?,?,?)",
            (f"agent:{sender}", "message.queued", f"mail:{mid}",
             json.dumps({"to": to, "preview": content[:120]}, ensure_ascii=False), now_iso()))
    return {"id": mid, "status": "queued"}


@app.get("/api/messages/inbox")
def inbox(limit: int = 12, remote_user: str = Header(default="")):
    """Conversation view for one agent: rows addressed to them (inbound) and
    sent by them (outbound) -- the voice-side filters expect BOTH to appear,
    mirroring the upstream core API (see _relay_watch sender==me comment)."""
    agent = (remote_user or "").strip().lower()
    if not agent:
        return JSONResponse({"error": "Remote-User required"}, status_code=400)
    with db() as con:
        rows = con.execute(
            "SELECT * FROM mail WHERE recipient = ? OR sender = ? ORDER BY id DESC LIMIT ?",
            (agent, agent, limit)).fetchall()
    conv = []
    for r in reversed(rows):
        conv.append({
            "id": r["id"],
            "direction": "inbound" if r["recipient"] == agent else "outbound",
            "channel_type": r["channel"],
            "sender": r["sender"],
            "recipient": r["recipient"],
            "status": r["status"],
            "content": r["content"],
            "created_at": r["created_at"],
        })
    return {"conversation": conv}


@app.post("/api/events")
async def post_event(request: Request, remote_user: str = Header(default="")):
    """Executor-facing (Flint in Etap 2, tests now): append an event. The voice
    inline-verify reads these; events are the ground truth that outranks prose."""
    b = await request.json()
    actor = (b.get("actor") or f"agent:{remote_user}").strip()
    etype = (b.get("event_type") or "").strip()
    if not actor or not etype:
        return JSONResponse({"error": "actor and event_type required"}, status_code=400)
    with db() as con:
        cur = con.execute(
            "INSERT INTO events (actor, event_type, entity_id, payload, ts) VALUES (?,?,?,?,?)",
            (actor, etype, (b.get("entity_id") or ""),
             json.dumps(b.get("payload") or {}, ensure_ascii=False), now_iso()))
    return {"id": cur.lastrowid}


@app.get("/api/events")
def get_events(actor: str = "", since: str = "", limit: int = 40):
    q = "SELECT * FROM events WHERE 1=1"
    args = []
    if actor:
        q += " AND actor = ?"
        args.append(actor)
    if since:
        q += " AND ts >= ?"
        args.append(since)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with db() as con:
        rows = con.execute(q, args).fetchall()
    return {"events": [
        {"id": r["id"], "actor": r["actor"], "event_type": r["event_type"],
         "entity_id": r["entity_id"], "payload": json.loads(r["payload"] or "{}"),
         "ts": r["ts"]} for r in reversed(rows)]}


@app.post("/api/messages/{mid}/status")
async def set_status(mid: int, request: Request):
    """Bridge-facing: advance a mail row through new -> routed -> replied/failed.
    Deterministic executor plumbing; no auth beyond the internal network."""
    b = await request.json()
    status = (b.get("status") or "").strip()
    if status not in ("new", "routed", "replied", "failed"):
        return JSONResponse({"error": "bad status"}, status_code=400)
    with db() as con:
        cur = con.execute("UPDATE mail SET status = ? WHERE id = ?", (status, mid))
        if cur.rowcount == 0:
            return JSONResponse({"error": "not found"}, status_code=404)
    return {"id": mid, "status": status}


@app.post("/api/messages/record-voice")
async def record_voice(request: Request):
    b = await request.json()
    identity = (b.get("identity") or "").strip()
    turns = b.get("turns") or []
    if not identity or not turns:
        return JSONResponse({"error": "identity and turns required"}, status_code=400)
    ts = now_iso()
    with db() as con:
        for t in turns:
            con.execute(
                "INSERT INTO voice_turns (identity, session_id, agent, role, text, ts) VALUES (?,?,?,?,?,?)",
                (identity, b.get("session_id"), b.get("agent"), t.get("role", ""), t.get("text", ""), ts))
    return {"stored": len(turns)}


# Etap 3b (task #2754): Mesh-contract memory adapter backed by agent-memory
# per-family .db. Included last so app-native exact routes take precedence over
# the adapter GET /{guid} single-segment catch.
# Last, after every router: the guard walks the routing table, so it has to be able to
# see all of it.
import admin as _admin_mod  # noqa: E402  (for the session reader)

app.include_router(admin_router)
app.include_router(enroll_router)
app.include_router(memory_router)
app.include_router(registry_router)

cpauth.install(app, _admin_mod._get_email)
