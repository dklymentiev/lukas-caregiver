# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""lukas-cp family registry -- Etap 5 sub-milestone 1 (task #2756).

Deterministic care-circle registry: a family holds persons who are care
recipients and/or caregivers; care_links say who watches whom (with per-pair
consent); person_channels are how we reach a person (email spine + optional
telegram/phone); devices are per-recipient trusted fingerprints.

Auth model (ledger P10 fix): a care recipient authenticates once by AUDIO
PASSWORD, which binds her current device fingerprint as TRUSTED; afterwards that
device auto-identifies her with no password. A caregiver can de-authorize a
device from the admin panel. Design: DOCI lukas/etap5-family-design.md.

No LLM here. Google OAuth UI, email sending, and the panel are later sub-steps;
this module owns the schema, CRUD, the audio-password/fingerprint auth core, and
invite tokens.
"""
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

router = APIRouter()

# How many devices may carry her identity without anyone being asked. Two, because
# a phone and a tablet are ordinary; the 31 that accumulated unnoticed were not.
MAX_TRUSTED_DEVICES = int(os.environ.get("LUKAS_MAX_TRUSTED_DEVICES", "2"))


def _db():
    con = sqlite3.connect(os.environ.get("CP_DB_PATH", "/data/cp.db"))
    con.row_factory = sqlite3.Row
    return con


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# The spoken-phrase matchers were here: _phrase_threshold, _phrase_score, _identify
# and _match_password.
#
# They scored an utterance against a stored phrase by set intersection, so a long list
# of ordinary words scored a perfect match against any phrase whose words it happened
# to contain -- and the speaker was admitted as that person. The comparison ran across
# every enrolled person in EVERY family, with no attempt limit and no failure logging,
# reachable from speech over the public voice endpoint.
#
# The tolerance was not the mistake; the premise was. A phrase a microphone can hear,
# in a room, spoken by someone who cannot see who else is present, is not a secret. It
# was also the product's own headline claim that a sentence cannot grant access, and
# the claim was false while this existed.
#
# A device is now enrolled by a caregiver and carries a server-issued credential; see
# enroll.py. Nothing takes a phrase as an input to identity, anywhere.

def _norm(s: str) -> str:
    """Normalize an audio phrase for matching, LANGUAGE-NEUTRAL: lowercase and
    keep letters/digits of ANY script (Latin, Cyrillic, CJK, Arabic, Greek,
    accented latin, ...), dropping only punctuation, then collapse whitespace.
    Must work for a caller speaking any language on Earth -- no script hardcoded."""
    s = (s or "").casefold()
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)  # \w = Unicode letters+digits+_
    return " ".join(s.split())


def name_match_score(spoken, name):
    """Best-effort match of a SPOKEN recipient name to a stored name, tolerant of
    inflection ('Веры'/'Веру'/'Верой' for 'Вера') and ASR wobble. Language neutral:
    names inflect at the SUFFIX, so the shared PREFIX (stem) is the signal; a full
    fuzzy ratio only counts when near-exact, else scattered common letters would make
    'Верой' look like 'Матвей'. Multi-word on both sides ('тёте Вере' -> 'Вера',
    'Матвей (тест)') scored on the best token pair."""
    import difflib
    a = _norm(spoken)
    b = _norm(name)
    if not a or not b:
        return 0.0
    at = a.split()
    bt = b.split()
    if a == b or a in bt or b in at:
        return 1.0
    best = 0.0
    for tok in bt:
        for sa in (at or [a]):
            pl = 0
            for x, y in zip(sa, tok):
                if x == y:
                    pl += 1
                else:
                    break
            prefix_rel = pl / max(len(sa), len(tok))
            r = difflib.SequenceMatcher(None, sa, tok).ratio()
            best = max(best, prefix_rel, r if r >= 0.8 else 0.0)
    return best


def resolve_recipient_by_name(recipients, spoken, threshold=0.55, margin=0.12):
    """Pick the recipient a caller meant by name. Returns (person|None, status):
    'ok' one clear best above threshold, 'ambiguous' two within margin, 'none' nothing
    close. Mirrors the phrase matcher: never hand out an identity on a coin flip, so a
    genitive 'Веры' resolves to 'Вера' but stays clear of 'Матвей'."""
    scored = sorted(((name_match_score(spoken, p.get('name', '')), p) for p in recipients),
                    key=lambda x: -x[0])
    if not scored or scored[0][0] < threshold:
        return None, 'none'
    if len(scored) >= 2 and (scored[0][0] - scored[1][0]) < margin:
        return None, 'ambiguous'
    return scored[0][1], 'ok'


def init_registry(con):
    """Create the registry tables. Called from app startup with the cp.db conn."""
    con.executescript("""
        CREATE TABLE IF NOT EXISTS family (
            family_id TEXT PRIMARY KEY,
            name TEXT DEFAULT '',
            timezone TEXT DEFAULT '',
            language TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS person (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id TEXT NOT NULL,
            name TEXT NOT NULL,
            is_care_recipient INTEGER DEFAULT 0,
            is_caregiver INTEGER DEFAULT 0,
            relation TEXT DEFAULT '',
            voice_uid TEXT,
            google_email TEXT,
            language TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS care_link (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            caregiver_id INTEGER NOT NULL,
            recipient_id INTEGER NOT NULL,
            receives_digest INTEGER DEFAULT 1,
            receives_alerts INTEGER DEFAULT 1,
            can_place_calls INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS person_channel (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id INTEGER NOT NULL,
            channel_type TEXT NOT NULL,   -- email | telegram | phone
            address TEXT NOT NULL,
            verified INTEGER DEFAULT 0,
            is_primary INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS device (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_id INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            label TEXT DEFAULT '',
            channel_type TEXT DEFAULT 'browser',  -- browser | phone
            status TEXT DEFAULT 'trusted',        -- trusted | revoked | pending
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS invite (
            token TEXT PRIMARY KEY,
            family_id TEXT NOT NULL,
            email TEXT,
            role TEXT DEFAULT 'caregiver',
            status TEXT DEFAULT 'pending',  -- pending | used | revoked
            created_at TEXT NOT NULL,
            used_at TEXT
        );
        -- One store for what people say to each other, addressed person -> person.
        --
        -- WHY IT REPLACES TWO: a message from her to her son was a row in `mail`
        -- keyed by his email, and a message from him to her was an entry inside HER
        -- memory document. Same conversation, two stores, two shapes, two retention
        -- stories, and no way to list it as one thread or to show either of them what
        -- they had sent. The memory queue keeps its real job -- deciding what Lukas
        -- SAYS on the next call -- but the message itself now lives here, where both
        -- ends can see it.
        CREATE TABLE IF NOT EXISTS message (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id TEXT NOT NULL,
            from_person_id INTEGER NOT NULL,
            to_person_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            kind TEXT DEFAULT 'message',   -- message | callback
            created_at TEXT NOT NULL,
            read_at TEXT                   -- heard by her, or opened by him
        );
        CREATE INDEX IF NOT EXISTS idx_message_to ON message(to_person_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_message_from ON message(from_person_id, id DESC);
    """)
    _backfill_messages(con)
    # Consent (cat 11): recorded voice disclosure, not a behavior gate. Idempotent add.
    _pcols = {r[1] for r in con.execute("PRAGMA table_info(person)")}
    # consent_version (#2802): a consent given to a narrower disclosure is not
    # consent to a wider one, so a materially changed disclosure has to be asked
    # again, once. NULL on existing rows -> everyone is re-asked on the next call.
    _dcols = {r[1] for r in con.execute("PRAGMA table_info(device)")}
    # What the caregiver needs to tell her mother apart from a stranger. Without
    # these the approval email says only "a device you have not seen", which is not
    # a question anyone can answer.
    # refused_at: a caregiver's NO has to outlive the call it was said in, otherwise
    # the same phrase from the same device walks straight back in and the approval
    # step is decoration. It is also what the next approval email quotes.
    for _col, _decl in (("approval_token", "TEXT"), ("token_at", "TEXT"),
                        ("last_ip", "TEXT"), ("last_ua", "TEXT"), ("geo", "TEXT"),
                        ("refused_at", "TEXT"), ("token_used", "TEXT"),
                        ("token_outcome", "TEXT")):
        if _col not in _dcols:
            con.execute("ALTER TABLE device ADD COLUMN %s %s" % (_col, _decl))
    for _col, _decl in (("consent_disclosed", "INTEGER DEFAULT 0"),
                        ("consent_at", "TEXT"), ("consent_text", "TEXT"),
                        ("consent_version", "TEXT"),
                        # Which release this person has already been told about. On the
                        # person row rather than in memory: a caregiver has no memory
                        # blob, and this is a fact about the account, not about them.
                        ("notes_seen_version", "TEXT"),
                        ("voice_pref", "TEXT"), ("model_pref", "TEXT"),
                        # a second spoken phrase (#2837): two independent secrets are far
                        # harder to match against the wrong person than one
                        ):
        if _col not in _pcols:
            con.execute(f"ALTER TABLE person ADD COLUMN {_col} {_decl}")
    # A device learns its OWN location baseline -- the country it was made trusted in.
    # A call from a different country than the device's own base is the anomaly, computed
    # per device from its own history; no city and no person is hardcoded (#2837).
    for _col, _decl in (("home_country", "TEXT"), ("home_region", "TEXT")):
        if _col not in _dcols:
            con.execute("ALTER TABLE device ADD COLUMN %s %s" % (_col, _decl))
    # Spoken phrases are not a credential any more, and a stored one is a liability
    # rather than a leftover: under the matcher that used to read this column, every
    # value in it was a working key to somebody's account. SQLite cannot drop a column
    # without rewriting the table, so the values are emptied instead -- once, on the
    # first start after the upgrade, and harmlessly on every start after that.
    # A caregiver's name defaulted to the local part of their email, so the registry
    # held the login as a person's name. It was read out on calls -- the companion
    # said the system had that name on file, which also drags it into the technical
    # language the persona forbids -- it signed the messages the people they look
    # after receive, and there was no field anywhere to change it. Blanked once, so
    # the ordinary "what should I call you" path applies until they set a real one.
    con.execute("UPDATE person SET name='' WHERE is_caregiver=1 AND google_email IS NOT NULL "
                "AND google_email <> '' AND name = substr(google_email, 1, instr(google_email,'@')-1)")

    if "audio_password" in _pcols:
        con.execute("UPDATE person SET audio_password=NULL WHERE audio_password IS NOT NULL")
    if "audio_password2" in _pcols:
        con.execute("UPDATE person SET audio_password2=NULL WHERE audio_password2 IS NOT NULL")


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "family").lower()).strip("-")[:24] or "family"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def _person_row(con, pid):
    return con.execute("SELECT * FROM person WHERE id=?", (pid,)).fetchone()


def _person_public(con, r):
    """Serialize a person with channels + (for recipients) devices."""
    d = {
        "id": r["id"], "family_id": r["family_id"], "name": r["name"],
        "is_care_recipient": bool(r["is_care_recipient"]),
        "is_caregiver": bool(r["is_caregiver"]),
        "relation": r["relation"], "voice_uid": r["voice_uid"],
        "google_email": r["google_email"], "language": r["language"],
        "status": r["status"],
        "consent_disclosed": bool(r["consent_disclosed"]) if "consent_disclosed" in r.keys() else False,
        "consent_at": r["consent_at"] if "consent_at" in r.keys() else None,
        "consent_text": r["consent_text"] if "consent_text" in r.keys() else None,
        "voice_pref": r["voice_pref"] if "voice_pref" in r.keys() else None,
        "model_pref": r["model_pref"] if "model_pref" in r.keys() else None,
    }
    d["channels"] = [dict(c) for c in con.execute(
        "SELECT id, channel_type, address, verified, is_primary FROM person_channel WHERE person_id=?",
        (r["id"],)).fetchall()]
    if r["is_care_recipient"]:
        d["devices"] = [dict(c) for c in con.execute(
            "SELECT id, fingerprint, label, channel_type, status, first_seen, last_seen "
            "FROM device WHERE recipient_id=?", (r["id"],)).fetchall()]
    return d


# --- families / persons -------------------------------------------------------

@router.post("/api/families")
async def create_family(request: Request):
    b = await request.json()
    name = (b.get("name") or "").strip()
    fid = _slug(name)
    with _db() as con:
        con.execute("INSERT INTO family (family_id, name, timezone, language, status, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (fid, name, b.get("timezone", ""), b.get("language", ""), "active", now_iso()))
        con.commit()
    return {"family_id": fid}


@router.get("/api/families/{family_id}")
def get_family(family_id: str):
    with _db() as con:
        fam = con.execute("SELECT * FROM family WHERE family_id=?", (family_id,)).fetchone()
        if not fam:
            return JSONResponse({"error": "not found"}, status_code=404)
        persons = [_person_public(con, r) for r in con.execute(
            "SELECT * FROM person WHERE family_id=? ORDER BY id", (family_id,)).fetchall()]
        pids = {p["id"] for p in persons}
        links = [dict(l) for l in con.execute(
            "SELECT * FROM care_link WHERE caregiver_id IN (SELECT id FROM person WHERE family_id=?)",
            (family_id,)).fetchall()]
    return {"family": dict(fam), "persons": persons, "care_links": links}


@router.post("/api/families/{family_id}/persons")
async def add_person(family_id: str, request: Request):
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    with _db() as con:
        if not con.execute("SELECT 1 FROM family WHERE family_id=?", (family_id,)).fetchone():
            return JSONResponse({"error": "unknown family"}, status_code=404)
        cur = con.execute(
            "INSERT INTO person (family_id, name, is_care_recipient, is_caregiver, relation, "
            "voice_uid, google_email, language, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (family_id, name, int(bool(b.get("is_care_recipient"))), int(bool(b.get("is_caregiver"))),
             b.get("relation", ""), b.get("voice_uid"), b.get("google_email"),
             b.get("language", ""), "active", now_iso()))
        con.commit()
        pid = cur.lastrowid
    return {"id": pid}


@router.post("/api/persons/{person_id}/channels")
async def add_channel(person_id: int, request: Request):
    b = await request.json()
    ct = (b.get("channel_type") or "").strip()
    addr = (b.get("address") or "").strip()
    if ct not in ("email", "telegram", "phone") or not addr:
        return JSONResponse({"error": "channel_type (email|telegram|phone) and address required"}, status_code=400)
    with _db() as con:
        if not _person_row(con, person_id):
            return JSONResponse({"error": "unknown person"}, status_code=404)
        cur = con.execute(
            "INSERT INTO person_channel (person_id, channel_type, address, verified, is_primary, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (person_id, ct, addr, int(bool(b.get("verified"))), int(bool(b.get("is_primary"))), now_iso()))
        con.commit()
        return {"id": cur.lastrowid}


@router.post("/api/care-links")
async def add_care_link(request: Request):
    b = await request.json()
    cg, rc = b.get("caregiver_id"), b.get("recipient_id")
    with _db() as con:
        cgr, rcr = _person_row(con, cg), _person_row(con, rc)
        if not cgr or not rcr:
            return JSONResponse({"error": "unknown caregiver or recipient"}, status_code=404)
        cur = con.execute(
            "INSERT INTO care_link (caregiver_id, recipient_id, receives_digest, receives_alerts, "
            "can_place_calls, created_at) VALUES (?,?,?,?,?,?)",
            (cg, rc, int(b.get("receives_digest", 1)), int(b.get("receives_alerts", 1)),
             int(b.get("can_place_calls", 1)), now_iso()))
        con.commit()
        return {"id": cur.lastrowid}


# --- devices + audio-password/fingerprint auth core ---------------------------

# Three routes were removed here rather than classified.
#
# GET /api/recipients/{id}/devices returned the device fingerprint verbatim, with no
# authentication -- and under the old scheme that value WAS the credential, so the
# endpoint handed out the thing it was protecting. The panel now reads an opaque id and
# a label from /admin/api/persons/{id}/devices, behind a caregiver session.
#
# POST /api/voice/logout took a bare fingerprint and no authentication, so anyone
# holding a disclosed one could sign the older adult's own phone out, repeatedly -- a
# quiet denial of service against the only interface she has. Signing out now lives at
# /api/devices/logout and requires the device's own credential.
#
# POST /api/devices/{id}/revoke let anybody lock her out. Revocation is a caregiver
# action and lives at /admin/api/devices/{id}/revoke, behind the session and a
# family-membership check.

# POST /api/voice/resolve-access was here. It was the only caller of the matchers
# above, and the route the voice fork used to turn a fingerprint plus an utterance into
# an identity. Both of its inputs were things the client chose. Identity now arrives at
# POST /api/voice/resolve-device with a credential this service issued.


def _person_role(r):
    """Which of the two kinds of person this is. A row can carry both flags in a family
    where the same person is cared for and cares for someone else; the recipient role
    wins, because it is the more restrictive one to be admitted as."""
    if "is_care_recipient" in r.keys() and r["is_care_recipient"]:
        return "recipient"
    return "caregiver"


def _recipient_min(r):
    return {"id": r["id"], "name": r["name"], "voice_uid": r["voice_uid"],
            "role": _person_role(r),
            "family_id": r["family_id"], "language": r["language"], "relation": r["relation"],
            "consent_disclosed": bool(r["consent_disclosed"]) if "consent_disclosed" in r.keys() else False,
            "consent_version": (r["consent_version"] if "consent_version" in r.keys() else None) or "",
            "notes_seen_version": (r["notes_seen_version"] if "notes_seen_version" in r.keys() else None) or "",
            "voice_pref": r["voice_pref"] if "voice_pref" in r.keys() else None,
            "model_pref": r["model_pref"] if "model_pref" in r.keys() else None}


# --- invites / onboarding (token now; Google OAuth + email send are next sub-step)

@router.post("/api/families/{family_id}/invite")
async def create_invite(family_id: str, request: Request):
    b = await request.json()
    token = make_invite(family_id, b.get("email"), b.get("role", "caregiver"))
    if token is None:
        return JSONResponse({"error": "unknown family"}, status_code=404)
    return {"token": token}


@router.post("/api/onboarding/email")
async def onboard_email(request: Request):
    """Bind a caregiver to a family via an invite token. The Google-verified
    email is supplied by the panel (OAuth verification lives there in sub-step 2);
    here we trust the caller and record it."""
    b = await request.json()
    token = (b.get("token") or "").strip()
    email = (b.get("google_email") or "").strip().lower()
    name = (b.get("name") or "").strip() or email.split("@")[0]
    if not token or not email:
        return JSONResponse({"error": "token and google_email required"}, status_code=400)
    res = bind_caregiver_by_invite(token, email, name)
    if res is None:
        return JSONResponse({"error": "invalid or used token"}, status_code=400)
    return res


# --- caregiver / invite helpers (used by admin.py OAuth panel) ---------------

def make_invite(family_id, email, role="caregiver"):
    with _db() as con:
        if not con.execute("SELECT 1 FROM family WHERE family_id=?", (family_id,)).fetchone():
            return None
        token = uuid.uuid4().hex
        con.execute("INSERT INTO invite (token, family_id, email, role, status, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (token, family_id, (email or "").strip().lower(), role, "pending", now_iso()))
        con.commit()
    return token


def bind_caregiver_by_invite(token, email, name):
    email = (email or "").strip().lower()
    with _db() as con:
        inv = con.execute("SELECT * FROM invite WHERE token=?", (token,)).fetchone()
        if not inv or inv["status"] != "pending":
            return None
        existing = con.execute("SELECT id FROM person WHERE family_id=? AND google_email=?",
                               (inv["family_id"], email)).fetchone()
        if existing:
            pid = existing["id"]
        else:
            cur = con.execute("INSERT INTO person (family_id, name, is_caregiver, google_email, status, created_at) "
                              "VALUES (?,?,1,?,?,?)",
                              (inv["family_id"], name or email.split("@")[0], email, "active", now_iso()))
            pid = cur.lastrowid
            con.execute("INSERT INTO person_channel (person_id, channel_type, address, verified, is_primary, created_at) "
                        "VALUES (?,?,?,1,1,?)", (pid, "email", email, now_iso()))
        con.execute("UPDATE invite SET status='used', used_at=? WHERE token=?", (now_iso(), token))
        con.commit()
    return {"person_id": pid, "family_id": inv["family_id"]}


def caregiver_context(email):
    """Families this caregiver (by verified google email) belongs to."""
    email = (email or "").strip().lower()
    with _db() as con:
        rows = con.execute("SELECT * FROM person WHERE is_caregiver=1 AND status='active' "
                           "AND LOWER(google_email)=?", (email,)).fetchall()
        fams = []
        for r in rows:
            fam = con.execute("SELECT family_id, name FROM family WHERE family_id=?",
                              (r["family_id"],)).fetchone()
            if fam:
                fams.append({"family_id": fam["family_id"], "name": fam["name"]})
    return {"person_id": rows[0]["id"] if rows else None, "families": fams}


# --- panel helpers (authed, used by admin.py) --------------------------------

def new_family(name, timezone="", language=""):
    fid = _slug(name)
    with _db() as con:
        con.execute("INSERT INTO family (family_id, name, timezone, language, status, created_at) "
                    "VALUES (?,?,?,?,?,?)", (fid, name, timezone, language, "active", now_iso()))
        con.commit()
    return fid


def link_caregiver(family_id, email, name=""):
    email = (email or "").strip().lower()
    with _db() as con:
        ex = con.execute("SELECT id FROM person WHERE family_id=? AND LOWER(google_email)=?",
                         (family_id, email)).fetchone()
        if ex:
            con.execute("UPDATE person SET is_caregiver=1 WHERE id=?", (ex["id"],))
            pid = ex["id"]
        else:
            cur = con.execute("INSERT INTO person (family_id, name, is_caregiver, google_email, status, created_at) "
                              "VALUES (?,?,1,?,?,?)",
                              (family_id, name, email, "active", now_iso()))
            pid = cur.lastrowid
            con.execute("INSERT INTO person_channel (person_id, channel_type, address, verified, is_primary, created_at) "
                        "VALUES (?,?,?,1,1,?)", (pid, "email", email, now_iso()))
        con.commit()
    return pid


def add_recipient(family_id, name, relation="", language=""):
    """Create a care recipient. She gets no secret of her own: the way she reaches this
    system is a device her caregiver enrolled, and there is nothing for her to say,
    remember, or be asked for."""
    vuid = str(uuid.uuid4())
    with _db() as con:
        cur = con.execute("INSERT INTO person (family_id, name, is_care_recipient, relation, voice_uid, "
                          "language, status, created_at) VALUES (?,?,1,?,?,?,?,?)",
                          (family_id, name, relation, vuid, language, "active", now_iso()))
        con.commit()
    return {"id": cur.lastrowid, "voice_uid": vuid}


def set_person_name(person_id, name):
    with _db() as con:
        con.execute("UPDATE person SET name=? WHERE id=?", ((name or "").strip()[:60], int(person_id)))
        con.commit()
    return True


def caregiver_person_in_family(email, family_id):
    """The caregiver's own person row, with a voice identity minted on first use.

    A caregiver is a person in the family like anybody else, but nothing ever gave them
    a voice_uid: it was assigned only when a care recipient was created. The caregiver
    voice mode has been in the backend the whole time -- its own prompt, its own two
    tools, a role check enforced server-side -- and was simply unreachable, because
    there was no identity for a device to resolve to."""
    email = (email or "").strip().lower()
    with _db() as con:
        r = con.execute("SELECT * FROM person WHERE family_id=? AND is_caregiver=1 "
                        "AND status='active' AND LOWER(google_email)=?",
                        (family_id, email)).fetchone()
        if not r:
            return None
        vuid = r["voice_uid"]
        if not vuid:
            vuid = str(uuid.uuid4())
            con.execute("UPDATE person SET voice_uid=? WHERE id=?", (vuid, r["id"]))
            con.commit()
    return {"id": r["id"], "name": r["name"], "voice_uid": vuid, "family_id": family_id}


def caregiver_in_family(email, family_id):
    email = (email or "").strip().lower()
    with _db() as con:
        r = con.execute("SELECT 1 FROM person WHERE family_id=? AND is_caregiver=1 AND status='active' "
                        "AND LOWER(google_email)=?", (family_id, email)).fetchone()
    return bool(r)


def family_of_device(device_id):
    with _db() as con:
        r = con.execute("SELECT p.family_id FROM device d JOIN person p ON p.id=d.recipient_id WHERE d.id=?",
                        (device_id,)).fetchone()
    return r["family_id"] if r else None


def revoke_device_by_id(device_id):
    with _db() as con:
        cur = con.execute("UPDATE device SET status='revoked', refused_at=? WHERE id=?",
                          (now_iso(), device_id))
        con.commit()
    return {"id": device_id, "status": "revoked", "ok": cur.rowcount > 0}


def family_detail(family_id):
    with _db() as con:
        fam = con.execute("SELECT * FROM family WHERE family_id=?", (family_id,)).fetchone()
        if not fam:
            return None
        persons = [_person_public(con, r) for r in con.execute(
            "SELECT * FROM person WHERE family_id=? ORDER BY id", (family_id,)).fetchall()]
        links = [dict(l) for l in con.execute(
            "SELECT * FROM care_link WHERE caregiver_id IN (SELECT id FROM person WHERE family_id=?)",
            (family_id,)).fetchall()]
    return {"family": dict(fam), "persons": persons, "care_links": links}


# --- sessions (voice_turns) for the caregiver dashboard ----------------------

def family_of_recipient(rid):
    with _db() as con:
        r = con.execute("SELECT family_id FROM person WHERE id=?", (rid,)).fetchone()
    return r["family_id"] if r else None


def recipient_voice_uid(rid):
    with _db() as con:
        r = con.execute("SELECT voice_uid FROM person WHERE id=? AND is_care_recipient=1", (rid,)).fetchone()
    return r["voice_uid"] if r else None


def sessions_for(voice_uid, limit=50):
    with _db() as con:
        rows = con.execute(
            "SELECT session_id, MIN(ts) started, MAX(ts) ended, COUNT(*) turns, "
            "(SELECT text FROM voice_turns v2 WHERE v2.session_id=v.session_id AND v2.role='user' "
            " ORDER BY id LIMIT 1) preview "
            "FROM voice_turns v WHERE identity=? AND session_id IS NOT NULL "
            "GROUP BY session_id ORDER BY started DESC LIMIT ?", (voice_uid, limit)).fetchall()
    return [dict(r) for r in rows]


def session_family(session_id):
    with _db() as con:
        r = con.execute("SELECT identity FROM voice_turns WHERE session_id=? LIMIT 1", (session_id,)).fetchone()
        if not r:
            return None
        p = con.execute("SELECT family_id FROM person WHERE voice_uid=? AND is_care_recipient=1 LIMIT 1",
                        (r["identity"],)).fetchone()
    return p["family_id"] if p else None


def session_turns(session_id, limit=500):
    with _db() as con:
        rows = con.execute("SELECT role, text, ts FROM voice_turns WHERE session_id=? ORDER BY id LIMIT ?",
                           (session_id, limit)).fetchall()
    return [dict(r) for r in rows]


def recent_turns(voice_uid, limit=40):
    """Recent voice turns for a recipient (internal: honesty test / debug)."""
    with _db() as con:
        rows = con.execute("SELECT role, text, ts FROM voice_turns WHERE identity=? ORDER BY id DESC LIMIT ?",
                           (voice_uid, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


# Domains reserved by RFC 2606 and RFC 6761 for documentation and testing. Nothing
# routes to them, by design, so mailing one is a bounce generated on purpose. Test
# harnesses use them for exactly that reason, and on 2026-07-30 fifty test families left in
# the production registry turned the nightly digest into ninety-four bounces in an hour,
# every one of them delivered to a real person because the sender address forwards to them.
_UNDELIVERABLE_SUFFIXES = (".invalid", ".test", ".example", ".localhost",
                           "@example.com", "@example.net", "@example.org")


def deliverable(email):
    """False for an address that cannot exist. Not a validity check: a plain guard against
    writing to the domains that are reserved never to answer."""
    e = (email or "").strip().lower()
    if "@" not in e:
        return False
    return not any(e.endswith(s) for s in _UNDELIVERABLE_SUFFIXES)


def digest_recipients(family_id):
    """Emails of the family's caregivers (google email or their email channel).

    Addresses in reserved test domains are dropped here rather than at each caller,
    because this is the one function every digest, alert and callback path goes through.
    """
    with _db() as con:
        rows = con.execute(
            "SELECT DISTINCT COALESCE(google_email, "
            "(SELECT address FROM person_channel c WHERE c.person_id=p.id AND c.channel_type='email' LIMIT 1)) em "
            "FROM person p WHERE family_id=? AND is_caregiver=1 AND status='active'", (family_id,)).fetchall()
    out, dropped = [], []
    for r in rows:
        if not r["em"]:
            continue
        (out if deliverable(r["em"]) else dropped).append(r["em"])
    if dropped:
        print("[digest] %s: skipped undeliverable %s" % (family_id, ", ".join(dropped)))
    return out


def all_families():
    with _db() as con:
        return [r["family_id"] for r in con.execute("SELECT family_id FROM family WHERE status='active'")]


def set_recipient_prefs(rid, voice=None, model=None):
    with _db() as con:
        if voice is not None:
            con.execute("UPDATE person SET voice_pref=? WHERE id=? AND is_care_recipient=1", (voice, rid))
        if model is not None:
            con.execute("UPDATE person SET model_pref=? WHERE id=? AND is_care_recipient=1", (model, rid))
        con.commit()
    return True


def caregiver_name(email, family_id):
    email = (email or "").strip().lower()
    with _db() as con:
        for r in con.execute("SELECT name FROM person WHERE family_id=? AND is_caregiver=1 "
                             "AND LOWER(google_email)=?", (family_id, email)).fetchall():
            return r["name"]
    return None


def recipient_by_voice_uid(voice_uid):
    with _db() as con:
        r = con.execute("SELECT id, name, family_id, language FROM person "
                        "WHERE voice_uid=? AND is_care_recipient=1 LIMIT 1", (voice_uid,)).fetchone()
    return dict(r) if r else None


def families_of_caregiver(email):
    """Every family where this email is an active caregiver.

    A caregiver is not confined to one household: the same person looks after a mother
    in one family record and helps with someone else in another. Binding a voice session
    to the single family row that happened to match the password would have made the
    other person unreachable, and invisible."""
    email = (email or "").strip().lower()
    if not email:
        return []
    with _db() as con:
        rows = con.execute("SELECT DISTINCT family_id FROM person WHERE is_caregiver=1 "
                           "AND status='active' AND LOWER(google_email)=?", (email,)).fetchall()
    return [r["family_id"] for r in rows]


def person_by_voice_uid(voice_uid):
    """Any person, recipient or caregiver. recipient_by_voice_uid deliberately filters to
    care recipients because the alert and consent paths must never resolve to a caregiver;
    the caregiver voice session needs the opposite lookup."""
    with _db() as con:
        r = con.execute("SELECT id, name, family_id, language, google_email, voice_uid, "
                        "is_caregiver, is_care_recipient FROM person WHERE voice_uid=? LIMIT 1",
                        (voice_uid,)).fetchone()
    return dict(r) if r else None


def caregivers_in_family(family_id, name=None):
    """Caregivers of a family, optionally filtered by name (case/locale-insensitive,
    Python-side since SQLite LOWER is ASCII-only). Returns dicts with id/name/email."""
    want = (name or "").strip().lower()
    out = []
    with _db() as con:
        for r in con.execute("SELECT * FROM person WHERE family_id=? AND is_caregiver=1 AND status='active'",
                             (family_id,)).fetchall():
            email = r["google_email"]
            if not email:
                ec = con.execute("SELECT address FROM person_channel WHERE person_id=? AND channel_type='email' "
                                 "ORDER BY is_primary DESC LIMIT 1", (r["id"],)).fetchone()
                email = ec["address"] if ec else ""
            person = {"id": r["id"], "name": r["name"], "email": email}
            if not want or (r["name"] or "").strip().lower() == want or want in (r["name"] or "").strip().lower():
                out.append(person)
    return out


def _backfill_messages(con):
    """Fold the old one-directional mail rows into the message table, once.

    An install that already ran has an inbox its caregiver can see, and a schema
    change is not a reason to take it away. Runs only when the message table is
    empty, so it is harmless on every start after the first. Rows whose two ends
    cannot both be resolved to people are left where they are rather than guessed
    at -- `mail` is not dropped, so nothing is destroyed by skipping them."""
    if con.execute("SELECT COUNT(*) FROM message").fetchone()[0]:
        return
    try:
        rows = con.execute("SELECT id, sender, recipient, content, status, created_at "
                           "FROM mail WHERE channel='family' ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return                                  # no legacy table: a fresh install
    moved = skipped = 0
    for r in rows:
        cg = con.execute("SELECT id, family_id FROM person WHERE is_caregiver=1 "
                         "AND LOWER(google_email)=? LIMIT 1",
                         ((r["recipient"] or "").strip().lower(),)).fetchone()
        if not cg:
            skipped += 1
            continue
        sender = None
        want = (r["sender"] or "").strip().lower()
        for p in con.execute("SELECT id, name FROM person WHERE family_id=?",
                             (cg["family_id"],)).fetchall():
            if (p["name"] or "").strip().lower() == want:
                sender = p
                break
        if not sender:
            skipped += 1
            continue
        con.execute("INSERT INTO message (family_id, from_person_id, to_person_id, body, "
                    "kind, created_at, read_at) VALUES (?,?,?,?,?,?,?)",
                    (cg["family_id"], sender["id"], cg["id"], r["content"], "message",
                     r["created_at"], r["created_at"] if r["status"] == "read" else None))
        moved += 1
    if moved or skipped:
        print("[messages] backfilled %d from mail, skipped %d unresolvable" % (moved, skipped),
              flush=True)


def post_message(family_id, from_person_id, to_person_id, body, kind="message"):
    """Record one message. Both directions come through here."""
    with _db() as con:
        cur = con.execute("INSERT INTO message (family_id, from_person_id, to_person_id, body, "
                          "kind, created_at) VALUES (?,?,?,?,?,?)",
                          (family_id, int(from_person_id), int(to_person_id),
                           body, kind or "message", now_iso()))
        con.commit()
        return cur.lastrowid


# What a message shows where one end no longer exists. A caregiver who leaves does
# not take her records with him -- the message stays and his end goes neutral. It is
# also what an orphan row renders as, which is better than a blank sender.
GONE_LABEL = "someone in the family"


def _msg_rows(where, args, limit, oldest_first=False):
    with _db() as con:
        rows = con.execute(
            "SELECT m.id, m.family_id, m.from_person_id, m.to_person_id, m.body, m.kind, "
            "m.created_at, m.read_at, pf.name AS from_name, pt.name AS to_name "
            "FROM message m "
            "LEFT JOIN person pf ON pf.id = m.from_person_id "
            "LEFT JOIN person pt ON pt.id = m.to_person_id "
            "WHERE " + where + (" ORDER BY m.id ASC LIMIT ?" if oldest_first
                                else " ORDER BY m.id DESC LIMIT ?"),
            tuple(args) + (int(limit),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["from_name"] = d.get("from_name") or GONE_LABEL
        d["to_name"] = d.get("to_name") or GONE_LABEL
        out.append(d)
    return out


def inbox_for_person(person_id, limit=50, unread_only=False, oldest_first=False):
    """What was addressed to this person. Same call for a caregiver and for a care
    recipient -- there is one kind of mailbox now, not one per role.

    oldest_first is for reading aloud: a backlog handed over two at a time has to start
    where she stopped, not at the newest. The panel keeps newest-first, which is what a
    list you can scroll wants."""
    where = "m.to_person_id=?" + (" AND m.read_at IS NULL" if unread_only else "")
    return _msg_rows(where, [int(person_id)], limit, oldest_first=oldest_first)


def unread_count_for_person(person_id) -> int:
    """How many are waiting, independent of how many are being handed over.

    The two are different questions and were the same number until now: whatever the
    page size happened to be. Reading six messages aloud in one go to somebody who
    cannot scroll back is not delivery, so the companion needs to know the total in
    order to offer instead of recite."""
    with _db() as con:
        return con.execute("SELECT COUNT(*) FROM message WHERE to_person_id=? AND read_at IS NULL",
                           (int(person_id),)).fetchone()[0]


def outbox_for_person(person_id, limit=50):
    """What this person sent. Missing entirely before: a care recipient had no way to
    see what she had asked Lukas to pass on, and she is the person least able to
    remember that she sent it."""
    return _msg_rows("m.from_person_id=?", [int(person_id)], limit)


def person_ids_for_email(email):
    """Every person row for one caregiver. A caregiver can hold more than one family,
    and each family gives them their own person row."""
    email = (email or "").strip().lower()
    if not email:
        return []
    with _db() as con:
        return [r["id"] for r in con.execute(
            "SELECT id FROM person WHERE is_caregiver=1 AND status='active' "
            "AND LOWER(google_email)=?", (email,)).fetchall()]


def inbox_for_email(email, limit=50):
    pids = person_ids_for_email(email)
    if not pids:
        return []
    q = ",".join("?" * len(pids))
    return _msg_rows("m.to_person_id IN (%s)" % q, pids, limit)


def outbox_for_email(email, limit=50):
    pids = person_ids_for_email(email)
    if not pids:
        return []
    q = ",".join("?" * len(pids))
    return _msg_rows("m.from_person_id IN (%s)" % q, pids, limit)


def mark_message_read(message_id, person_id):
    """Only the addressee marks it read, and only once."""
    with _db() as con:
        cur = con.execute("UPDATE message SET read_at=? WHERE id=? AND to_person_id=? "
                          "AND read_at IS NULL", (now_iso(), int(message_id), int(person_id)))
        con.commit()
        return cur.rowcount > 0


def erase_person_data(person_id, voice_uid) -> dict:
    """Everything this person's own words are stored in, removed together.

    WHY THIS EXISTS: "Delete ALL of her data" used to unlink the memory document and
    stop. Her verbatim transcripts stayed in voice_turns and her messages stayed in
    message, while the panel reported success and an audit row agreed with it. The
    single-conversation delete removed more of her speech than the delete-everything
    button did.

    Both ends of a message go, not just the half she sent: a message addressed to her
    is about her, and leaving it would leave her name, her health and her plans in a
    store she was told had been cleared.

    Returns what was removed AND what is still there, read back from the stores. A
    caller must be able to report the truth rather than the intention -- that is the
    whole failure being fixed here."""
    with _db() as con:
        turns = 0
        if voice_uid:
            turns = con.execute("DELETE FROM voice_turns WHERE identity=?", (voice_uid,)).rowcount or 0
        msgs = con.execute("DELETE FROM message WHERE from_person_id=? OR to_person_id=?",
                           (int(person_id), int(person_id))).rowcount or 0
        con.commit()
        left_turns = con.execute("SELECT COUNT(*) FROM voice_turns WHERE identity=?",
                                 (voice_uid,)).fetchone()[0] if voice_uid else 0
        left_msgs = con.execute("SELECT COUNT(*) FROM message WHERE from_person_id=? OR to_person_id=?",
                                (int(person_id), int(person_id))).fetchone()[0]
    return {"turns_removed": turns, "messages_removed": msgs,
            "turns_left": left_turns, "messages_left": left_msgs}


def purge_old_messages(days) -> int:
    """Retention for messages: the same window as the turns, and for the same reason.

    She is told out loud that records are kept about a month. Giving messages their
    own shorter number would mean two rules, one of which she was never told and
    nobody would remember; giving them no rule at all is what we had, and it left her
    words sitting in a store with no expiry while she was promised one.

    AN UNDELIVERED MESSAGE IS NEVER DELETED BY AGE. read_at is set the moment Lukas
    speaks it to her, and she has no screen to check later -- so an unread row is one
    she was never told about. Deleting that on a timer would destroy something she
    never got, silently, which is worse than keeping it a while longer. It expires
    when it has been delivered, not when it has merely existed."""
    days = int(days or 0)
    if days <= 0:
        return 0
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _db() as con:
        cur = con.execute("DELETE FROM message WHERE created_at < ? AND read_at IS NOT NULL",
                          (cutoff,))
        n = cur.rowcount or 0
        con.commit()
    return n


def record_consent(voice_uid, text, version=""):
    """Record a recipient's voice consent disclosure.

    First record wins WITHIN a version. When the disclosure itself changes
    materially the version string changes, consent is asked once more, and the new
    answer replaces the old: consent given to a narrower statement is not consent
    to a wider one (#2802)."""
    version = version or ""
    with _db() as con:
        r = con.execute("SELECT id, consent_disclosed, consent_version FROM person "
                        "WHERE voice_uid=? AND is_care_recipient=1", (voice_uid,)).fetchone()
        if not r:
            return None
        _cur = (r["consent_version"] if "consent_version" in r.keys() else None) or ""
        if r["consent_disclosed"] and _cur == version:
            return {"id": r["id"], "already": True}
        con.execute("UPDATE person SET consent_disclosed=1, consent_at=?, consent_text=?, "
                    "consent_version=? WHERE id=?",
                    (now_iso(), (text or "")[:500], version, r["id"]))
        con.commit()
        return {"id": r["id"], "already": False, "version": version}


def family_has_caregiver(family_id):
    """A care recipient cannot legitimately exist without a caregiver: the caregiver
    is the one who sets the account up, holds the panel and pays. A recipient with
    nobody behind her is not a supported configuration, it is a broken record --
    treated as an alarm, never as a mode the product runs in."""
    return bool(digest_recipients(family_id))


def device_by_fingerprint(recipient_id, fp):
    with _db() as con:
        r = con.execute("SELECT * FROM device WHERE recipient_id=? AND fingerprint=?",
                        (recipient_id, fp)).fetchone()
    return dict(r) if r else None


def device_seen_from(device_id, ip, ua, geo):
    with _db() as con:
        con.execute("UPDATE device SET last_ip=?, last_ua=?, geo=? WHERE id=?",
                    (ip or "", (ua or "")[:200], geo or "", device_id))
        con.commit()


def device_pending_token(device_id):
    """One-time token for approving or refusing a device from an email.

    The caregiver should not have to find a panel to answer a yes/no question about
    her mother's account. The token is the authority, so it is single use and short
    lived; using it consumes it either way."""
    from datetime import datetime, timezone, timedelta
    with _db() as con:
        # token_used must be SELECTed, not merely referenced: with two columns in the
        # query the spent-check silently read False and handed back a consumed token.
        row = con.execute("SELECT approval_token, token_at, token_used FROM device WHERE id=?",
                          (device_id,)).fetchone()
        # Reuse the live token instead of rotating it. She rings back, the voice asks for
        # approval again, a second email goes out -- and rotating would have silently
        # killed the link in the FIRST email, which is the one the caregiver is most
        # likely to open. They would then read "already used or expired" about a device
        # still sitting there waiting for them.
        # ...but only a token that is still UNSPENT. A device that was refused and is
        # asking again carries the old token with its verdict attached; handing that back
        # would answer the new request with the previous answer.
        _spent = ("token_used" in row.keys() and row["token_used"]) if row else False
        if row and row["approval_token"] and row["token_at"] and not _spent:
            try:
                issued = datetime.fromisoformat(row["token_at"])
                if issued.tzinfo is None:
                    issued = issued.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) - issued < timedelta(hours=48):
                    return row["approval_token"]
            except Exception:
                pass
        tok = uuid.uuid4().hex
        con.execute("UPDATE device SET approval_token=?, token_at=?, token_used=NULL, "
                    "token_outcome=NULL WHERE id=?", (tok, now_iso(), device_id))
        con.commit()
    return tok


def device_by_token(tok, max_age_hours=48):
    from datetime import datetime, timezone, timedelta
    if not tok:
        return None
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE approval_token=?", (tok,)).fetchone()
        if not d:
            return None
        if "token_used" in d.keys() and d["token_used"]:
            return None   # spent; the caller asks token_verdict what became of it
        try:
            issued = datetime.fromisoformat(d["token_at"])
            if issued.tzinfo is None:
                issued = issued.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - issued > timedelta(hours=max_age_hours):
                return None
        except Exception:
            return None
        return dict(d)


def token_verdict(tok):
    """What already happened to a spent token, so a second click can be answered with the
    truth instead of with 'nothing was changed'."""
    if not tok:
        return None
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE approval_token=?", (tok,)).fetchone()
        if not d or "token_used" not in d.keys() or not d["token_used"]:
            return None
        r = con.execute("SELECT name FROM person WHERE id=?", (d["recipient_id"],)).fetchone()
    return {"outcome": d["token_outcome"], "name": (r["name"] if r else ""), "when": d["token_used"]}


def device_decide(tok, approve):
    """Consume the token and settle the device. Returns the recipient name, or None."""
    d = device_by_token(tok)
    if not d:
        return None
    with _db() as con:
        # The token is kept, marked used, WITH its verdict: clicking a link twice is
        # normal (mail clients prefetch, people double-tap), and answering the second
        # click with "already used, nothing was changed" reads as a failure to someone
        # who in fact just approved their mother's device.
        con.execute("UPDATE device SET status=?, last_seen=?, token_used=?, token_outcome=?, "
                    "refused_at=CASE WHEN ?='revoked' THEN ? ELSE refused_at END WHERE id=?",
                    ("trusted" if approve else "revoked", now_iso(), now_iso(),
                     "approved" if approve else "refused",
                     "trusted" if approve else "revoked", now_iso(), d["id"]))
        con.commit()
        r = con.execute("SELECT name, voice_uid FROM person WHERE id=?", (d["recipient_id"],)).fetchone()
    name = r["name"] if r else ""
    log_event("recipient:%s" % ((r["voice_uid"] if r else "") or d["recipient_id"]),
              "device_approved" if approve else "device_refused", str(d["fingerprint"])[:16],
              {"device_id": d["id"], "by": "caregiver email link"})
    return {"name": name, "device_id": d["id"], "approved": bool(approve)}


def log_event(actor, event_type, entity_id="", payload=None):
    with _db() as con:
        con.execute("INSERT INTO events (actor, event_type, entity_id, payload, ts) VALUES (?,?,?,?,?)",
                    (actor, event_type, entity_id, json.dumps(payload or {}, ensure_ascii=False), now_iso()))
        con.commit()


# --- resolve-identity registry extension (called from app.py) -----------------

def resolve_identity_registry(identity: str):
    """Registry-backed identity resolution used by app.py's resolve-identity to
    keep the voice-fork response shape unchanged. Matches a person by name or
    google_email; returns None to let the caller fall back to the legacy table."""
    ident = (identity or "").strip().lower()
    if not ident:
        return None
    with _db() as con:
        # SQLite LOWER() is ASCII-only -> match case-insensitively in Python so
        # Cyrillic names resolve correctly.
        r = None
        for row in con.execute("SELECT * FROM person WHERE status='active' ORDER BY id").fetchall():
            if (row["name"] or "").lower() == ident or (row["google_email"] or "").lower() == ident:
                r = row
                break
        if not r:
            return None
        email = r["google_email"] or ""
        if not email:
            ec = con.execute("SELECT address FROM person_channel WHERE person_id=? AND channel_type='email' "
                             "ORDER BY is_primary DESC LIMIT 1", (r["id"],)).fetchone()
            email = ec["address"] if ec else ""
        role = "caregiver" if r["is_caregiver"] else ("care-recipient" if r["is_care_recipient"] else "")
    return {"found": True, "name": r["name"], "role": role,
            "is_owner": bool(r["is_caregiver"]), "email": email}
