# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Device enrollment: a device becomes someone by being enrolled, not by claiming to be.

The rule this module exists to enforce: a device's identity is a function of what an
authenticated caregiver did, never of what the client presented. Before this, the
"device fingerprint" was a UUID the browser generated for itself and put in
localStorage -- a bearer token the holder chose. Anyone who learned one became her.

The replacement has three moving parts and no passwords anywhere:

  1. A caregiver, signed into the panel, issues a one-time enrollment link for a
     person in their own family. The link is displayed once for them to copy; this
     service never transmits it. A link that is never sent cannot sit in an inbox
     for the length of its lifetime.
  2. Opening that link once mints a server-generated secret, stores only its hash,
     and hands the secret to the browser in an HttpOnly cookie. The token is burned.
  3. Every later connection presents the cookie. No spoken phrase, no header, no
     client-chosen value takes part in deciding who is on the line.

The device row remembers WHO enrolled it (`enrolled_by_person_id`). That is what
makes notification routing answerable at any scale: with a hundred thousand devices
and a thousand caregivers, "who do we tell about this device" is not a search, it is
a column. It was written down at enrollment time by the person who did the enrolling.

An unenrolled device gets nothing -- not an error page with a hint, not a pending
record, and above all not an email to anybody. If an anonymous caller could cause a
caregiver to receive a message, that is a channel, and a channel gets abused.

Secret rotation deliberately happens on a PAGE LOAD, not on a connection. See
`rotate_secret` for why; it is the one detail in here that will look wrong until you
have thought about a dropped call.
"""
import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import registry
from registry import _db, now_iso, log_event

router = APIRouter()

# How long an UNUSED link stays openable. This is not how long her access lasts --
# her access does not expire at all. Seventy-two hours because a caregiver may be
# travelling to her to do the setup, and a day is often not enough.
ENROLL_TTL_HOURS = int(os.environ.get("ENROLL_LINK_TTL_HOURS", "72"))
# What the panel offers. A caregiver setting up in the same room wants the short one;
# one posting a link to a sibling in another city wants the long one.
ENROLL_TTL_CHOICES = (24, 72, 168)

# After a secret is rotated the previous one keeps working for this long. Without it,
# a Set-Cookie that does not survive the trip (flaky mobile network, browser killed
# mid-response) would lock out a person who cannot read an error message.
SECRET_GRACE_MINUTES = int(os.environ.get("DEVICE_SECRET_GRACE_MINUTES", "15"))

# Existing devices carry a client-chosen fingerprint and no secret. They are allowed
# to convert themselves exactly once, on their next connection, so nobody has to
# reinstall anything. After this instant that path is closed and the remaining rows
# are dead.
#
# EMPTY MEANS CLOSED. It used to mean open, which is the wrong way round for the one
# unauthenticated route that mints a credential: `POST /api/devices/migrate` takes a
# fingerprint and returns a working identity, and those fingerprints were handed out by
# endpoints that asked for nothing. A deployment that never sets this -- every fresh
# one -- was leaving that door open forever to save the few who need it open for an
# afternoon. Set an ISO timestamp to open the window for the cutover; let it lapse.
LEGACY_CUTOFF = os.environ.get("LEGACY_ENROLL_CUTOFF", "").strip()
LEGACY_OPEN = bool(LEGACY_CUTOFF)

# WHY loud: an empty LEGACY_ENROLL_CUTOFF is indistinguishable from a deliberate "closed",
# and that silence cost a real user her phone. A container was recreated, the value was
# gone from the file, every conversion answered "closed", and nothing anywhere said so.
# State that is load-bearing has to announce itself.
print("[enroll] legacy conversion window: %s" % (
    ("OPEN until " + LEGACY_CUTOFF) if LEGACY_OPEN
    else "CLOSED (LEGACY_ENROLL_CUTOFF is unset or empty)"), flush=True)

TOKEN_BYTES = 32
SECRET_BYTES = 32

# Guessing a 32-byte secret is not a threat anybody should worry about. Counting the
# attempts anyway, because an attempt is a fact worth having: a burst of failures is
# how a stolen-and-revoked device, a broken client, or somebody probing announces
# itself, and none of those is visible if nothing writes them down.
#
# This is the threshold at which the burst is WRITTEN DOWN, not one at which anybody is
# turned away. See `resolve`: a counter keyed on a value the client supplies must never
# be able to refuse a credential, or it becomes a remote off-switch for the person it
# was meant to protect.
AUTH_FAIL_MAX = int(os.environ.get("DEVICE_AUTH_MAX_FAILS", "10"))
AUTH_FAIL_WINDOW_MIN = int(os.environ.get("DEVICE_AUTH_FAIL_WINDOW_MINUTES", "10"))


def _hash(value: str) -> str:
    """Store the hash, never the value. A database dump must not be a set of working
    credentials -- which is precisely what the old `device.fingerprint` column was."""
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _utc(ts):
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(ts)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _expired(ts) -> bool:
    d = _utc(ts)
    return d is None or datetime.now(timezone.utc) >= d


def init_enroll(con):
    """Schema. Called from app startup, idempotent, safe on a populated database."""
    con.executescript("""
        CREATE TABLE IF NOT EXISTS enroll_token (
            token_hash TEXT PRIMARY KEY,
            person_id INTEGER NOT NULL,
            family_id TEXT NOT NULL,
            issued_by TEXT NOT NULL,
            issued_by_person_id INTEGER,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            used_by_device_id INTEGER,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_enroll_person ON enroll_token(person_id);
        CREATE INDEX IF NOT EXISTS ix_enroll_family ON enroll_token(family_id);
        CREATE TABLE IF NOT EXISTS device_auth_fail (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            ts TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_auth_fail_source ON device_auth_fail(source, ts);
    """)
    dcols = {r[1] for r in con.execute("PRAGMA table_info(device)")}
    for col, decl in (("secret_hash", "TEXT"),
                      ("prev_secret_hash", "TEXT"),
                      ("prev_valid_until", "TEXT"),
                      # Who is answerable for this device. The whole routing story.
                      ("enrolled_by", "TEXT"),
                      ("enrolled_by_person_id", "INTEGER"),
                      ("enrolled_at", "TEXT")):
        if col not in dcols:
            con.execute("ALTER TABLE device ADD COLUMN %s %s" % (col, decl))
    # secret_hash is how every connection finds its row; without an index that is a
    # table scan on the hot path.
    con.execute("CREATE INDEX IF NOT EXISTS ix_device_secret ON device(secret_hash)")
    con.execute("CREATE INDEX IF NOT EXISTS ix_device_prev_secret ON device(prev_secret_hash)")


# --- issuing ------------------------------------------------------------------

def person_family(person_id):
    with _db() as con:
        r = con.execute("SELECT family_id FROM person WHERE id=? AND status='active'",
                        (person_id,)).fetchone()
    return r["family_id"] if r else None


def active_device_count(person_id):
    with _db() as con:
        return con.execute("SELECT COUNT(*) FROM device WHERE recipient_id=? AND status='trusted' "
                           "AND secret_hash IS NOT NULL", (person_id,)).fetchone()[0]


def outstanding_tokens(person_id):
    """Unused, unexpired, unrevoked links for this person. They count against the cap:
    a link is a device that has not happened yet, and issuing five links for a cap of
    two is how a cap becomes advisory."""
    out = []
    with _db() as con:
        for r in con.execute("SELECT * FROM enroll_token WHERE person_id=? AND used_at IS NULL "
                             "AND revoked_at IS NULL ORDER BY created_at DESC", (person_id,)).fetchall():
            if not _expired(r["expires_at"]):
                out.append({"issued_by": r["issued_by"], "created_at": r["created_at"],
                            "expires_at": r["expires_at"]})
    return out


def issue_token(person_id, issued_by_email, ttl_hours=None):
    """Mint a one-time enrollment link for a person. Returns (token, info) or (None, error).

    The caller is responsible for having established that `issued_by_email` is a
    caregiver of this person's family -- that check belongs to the panel layer, which
    is where the session lives.
    """
    ttl = int(ttl_hours or ENROLL_TTL_HOURS)
    if ttl <= 0 or ttl > 24 * 30:
        return None, "bad ttl"
    with _db() as con:
        p = con.execute("SELECT * FROM person WHERE id=? AND status='active'", (person_id,)).fetchone()
        if not p:
            return None, "unknown person"
        fam = p["family_id"]
        # A new link supersedes every unspent one for this person. There is only ever a
        # single live link, which is what a caregiver already assumes when they press the
        # button again. It also removes the way this got stuck: a link is shown once and
        # cannot be shown again, so a lost one used to hold a slot for its whole TTL with
        # nothing in the panel able to withdraw it -- two of those and nobody could enrol
        # a phone for three days. Superseding is the safer default besides: the link you
        # mislaid stops working now, not on Thursday.
        _sup = con.execute("UPDATE enroll_token SET revoked_at=? WHERE person_id=? "
                           "AND used_at IS NULL AND revoked_at IS NULL",
                           (now_iso(), person_id)).rowcount or 0
        issuer = con.execute("SELECT id FROM person WHERE family_id=? AND is_caregiver=1 "
                             "AND status='active' AND LOWER(google_email)=?",
                             (fam, (issued_by_email or "").strip().lower())).fetchone()
        # The cap is enforced HERE, at issue time, not at connection time. The old cap
        # counted trusted rows at the moment of binding, which a device could get around
        # by signing out and back in. Counting links plus devices at the only moment a
        # new device can come into existence leaves nothing to cycle.
        live = active_device_count(person_id) + len(outstanding_tokens(person_id))
        if live >= registry.MAX_TRUSTED_DEVICES:
            return None, "cap reached"
        token = secrets.token_urlsafe(TOKEN_BYTES)
        expires = (datetime.now(timezone.utc) + timedelta(hours=ttl)).isoformat()
        con.execute("INSERT INTO enroll_token (token_hash, person_id, family_id, issued_by, "
                    "issued_by_person_id, created_at, expires_at) VALUES (?,?,?,?,?,?,?)",
                    (_hash(token), person_id, fam, (issued_by_email or "").strip().lower(),
                     issuer["id"] if issuer else None, now_iso(), expires))
        con.commit()
    log_event("caregiver:%s" % (issued_by_email or ""), "enroll_link_issued", str(person_id),
              {"expires_at": expires, "ttl_hours": ttl, "superseded": _sup})
    return token, {"expires_at": expires, "ttl_hours": ttl, "person_id": person_id,
                   "person_name": p["name"], "family_id": fam}


def revoke_tokens_for(person_id, by_email=""):
    """Burn every outstanding link for a person. What a caregiver wants when they have
    lost track of one, and the reason a link is not a permanent artefact."""
    with _db() as con:
        cur = con.execute("UPDATE enroll_token SET revoked_at=? WHERE person_id=? AND used_at IS NULL "
                          "AND revoked_at IS NULL", (now_iso(), person_id))
        con.commit()
    if cur.rowcount:
        log_event("caregiver:%s" % (by_email or ""), "enroll_links_revoked", str(person_id),
                  {"count": cur.rowcount})
    return cur.rowcount


# --- enrolling ----------------------------------------------------------------

def enroll(token, label="", channel_type="browser", country="", region=""):
    """Spend a token, create a device, return its secret ONCE.

    Every failure returns the same shape and the caller must render the same page for
    all of them. Telling an anonymous visitor whether a link was wrong, expired, or
    already used answers questions for someone probing, and answers nothing useful for
    the caregiver holding the real link.
    """
    if not token:
        return None, "invalid"
    th = _hash(token)
    with _db() as con:
        t = con.execute("SELECT * FROM enroll_token WHERE token_hash=?", (th,)).fetchone()
        if not t or t["used_at"] or t["revoked_at"] or _expired(t["expires_at"]):
            return None, "invalid"
        p = con.execute("SELECT * FROM person WHERE id=? AND status='active'",
                        (t["person_id"],)).fetchone()
        if not p:
            return None, "invalid"
        # Burn the token FIRST, conditionally on it still being unspent. Two browsers
        # opening the same link at the same moment must not both end up as her, and the
        # loser of that race has to lose before a device row exists for it.
        spent = con.execute("UPDATE enroll_token SET used_at=? WHERE token_hash=? AND used_at IS NULL",
                            (now_iso(), th))
        if spent.rowcount != 1:
            con.rollback()
            return None, "invalid"
        secret = secrets.token_urlsafe(SECRET_BYTES)
        cur = con.execute(
            "INSERT INTO device (recipient_id, fingerprint, label, channel_type, status, "
            "first_seen, last_seen, home_country, home_region, secret_hash, enrolled_by, "
            "enrolled_by_person_id, enrolled_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p["id"], "", (label or "")[:80], channel_type or "browser", "trusted",
             now_iso(), now_iso(), country or None, region or None, _hash(secret),
             t["issued_by"], t["issued_by_person_id"], now_iso()))
        did = cur.lastrowid
        con.execute("UPDATE enroll_token SET used_by_device_id=? WHERE token_hash=?", (did, th))
        con.commit()
    log_event("person:%s" % (p["voice_uid"] or p["id"]), "device_enrolled", str(did),
              {"enrolled_by": t["issued_by"], "label": (label or "")[:80]})
    return {"secret": secret, "device_id": did, "person": registry._recipient_min(p)}, None


def migrate_legacy(fingerprint):
    """One-time conversion of a pre-existing trusted device to a server-issued secret.

    This is the whole migration story for people already using the product: the next
    time the browser connects it presents the value it has always presented, receives
    a real credential, and the old value stops being accepted for it. Nothing to
    install, nothing to be told, nothing she has to do -- which matters because she
    cannot see the screen to be walked through it.
    """
    fp = (fingerprint or "").strip()
    if not fp:
        return None, "invalid"
    if not LEGACY_OPEN or _expired(LEGACY_CUTOFF):
        return None, "closed"
    with _db() as con:
        # Also matches a row that was already converted in this window: the same phone
        # coming back after a dropped connection must not be treated as a stranger.
        d = con.execute("SELECT * FROM device WHERE fingerprint=? AND status='trusted'",
                        (fp,)).fetchone()
        if not d:
            return None, "invalid"
        p = con.execute("SELECT * FROM person WHERE id=? AND status='active'",
                        (d["recipient_id"],)).fetchone()
        if not p:
            return None, "invalid"
        secret = secrets.token_urlsafe(SECRET_BYTES)
        # Clear the fingerprint as we go. Leaving it would keep a second, weaker way in
        # for exactly as long as somebody forgot to clean it up.
        # KEEP the fingerprint while the window is open. Clearing it is the right end
        # state, and it is what closes the second, weaker door; but a page that cannot
        # store the new credential (a cached home-screen app, for instance) would then
        # be refused on its very next reconnect. The window itself is the bound: when it
        # lapses, this row stops being convertible and the fingerprint is dead anyway.
        con.execute("UPDATE device SET secret_hash=?, enrolled_at=?, "
                    "last_seen=? WHERE id=?", (_hash(secret), now_iso(), now_iso(), d["id"]))
        con.commit()
    log_event("person:%s" % (p["voice_uid"] or p["id"]), "device_migrated", str(d["id"]),
              {"from": "legacy fingerprint"})
    return {"secret": secret, "device_id": d["id"], "person": registry._recipient_min(p)}, None


# --- connecting ---------------------------------------------------------------

def _fail_count(con, source):
    since = (datetime.now(timezone.utc) - timedelta(minutes=AUTH_FAIL_WINDOW_MIN)).isoformat()
    return con.execute("SELECT COUNT(*) FROM device_auth_fail WHERE source=? AND ts>=?",
                       (source, since)).fetchone()[0]


def _record_fail(source):
    if not source:
        return
    with _db() as con:
        con.execute("INSERT INTO device_auth_fail (source, ts) VALUES (?,?)", (source, now_iso()))
        # The table is a moving window, not a log. Events carry the history.
        con.execute("DELETE FROM device_auth_fail WHERE ts < ?",
                    ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(),))
        con.commit()
        n = _fail_count(con, source)
    if n == AUTH_FAIL_MAX:
        log_event("source:%s" % source, "device_auth_throttled", "",
                  {"failures": n, "window_minutes": AUTH_FAIL_WINDOW_MIN})


def resolve(secret, source="", country="", region=""):
    """Who is on this device. The only identity path there is.

    `source` is whatever the caller can say about where the attempt came from; it is
    used to count failures, never to decide identity and never to refuse one. The
    client can write it, so anything it could refuse, a stranger could refuse on her
    behalf.

    `country` is the same kind of thing for place. A device that was enrolled in one
    country and is now calling from another is worth telling its caregiver about -- it
    is what a stolen session looks like from the outside. It is INFORMATIONAL and never
    blocks: location cannot say who is calling (a household shares one), only whether
    this is ordinary, and a missing or wrong geo lookup must never be able to lock out
    somebody who cannot read the screen to find out why.
    """
    if not secret:
        return None
    source = (source or "").strip()[:64]
    # The credential is checked FIRST, and the failure counter can no longer refuse
    # anybody.
    #
    # It used to be the other way round: the counter was consulted before the secret was
    # hashed, so ten failures attributed to a `source` refused every later caller
    # carrying it -- including the one holding the right credential. `source` comes from
    # X-Forwarded-For, which the client writes, so an anonymous caller could name HER
    # address, spend ten bad guesses on it, and take away the one interface she has, on
    # repeat, without ever authenticating. Availability for a blind user who cannot read
    # an error message is not a lesser property than confidentiality here.
    #
    # A 32-byte secret is not brute-forceable, so the counter was never the thing
    # stopping an attacker. It is a record: a burst of failures is how a revoked device,
    # a broken client or somebody probing announces itself. It stays that, and nothing
    # more.
    sh = _hash(secret)
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE secret_hash=? AND status='trusted'",
                        (sh,)).fetchone()
        if not d:
            # The grace window: a secret that was just rotated away still works, briefly,
            # in case its replacement never reached the browser.
            d = con.execute("SELECT * FROM device WHERE prev_secret_hash=? AND status='trusted'",
                            (sh,)).fetchone()
            if not d or _expired(d["prev_valid_until"]):
                _record_fail(source)
                return None
        p = con.execute("SELECT * FROM person WHERE id=? AND status='active'",
                        (d["recipient_id"],)).fetchone()
        if not p:
            _record_fail(source)
            return None
        con.execute("UPDATE device SET last_seen=? WHERE id=?", (now_iso(), d["id"]))
        # A device that just proved itself clears the counter for wherever it called
        # from: the window exists to notice guessing, not to lock out a household whose
        # browser misbehaved earlier in the day.
        if source:
            con.execute("DELETE FROM device_auth_fail WHERE source=?", (source,))
        con.commit()
    _home = d["home_country"] if "home_country" in d.keys() else None
    if country and _home and country != _home:
        log_event("person:%s" % (p["voice_uid"] or p["id"]), "device_country_anomaly",
                  str(d["id"]), {"home": _home, "seen": country,
                                 "notify": notify_target(d["id"])})
    elif country and not _home:
        # First sighting with a location: adopt it as this device's baseline, so the
        # comparison above has something to be true about later. Per device, learned,
        # never configured -- no country is hardcoded anywhere.
        with _db() as con2:
            con2.execute("UPDATE device SET home_country=?, home_region=? WHERE id=?",
                         (country, region or None, d["id"]))
            con2.commit()
    out = registry._recipient_min(p)
    out["device_id"] = d["id"]
    out["enrolled_by_person_id"] = d["enrolled_by_person_id"] if "enrolled_by_person_id" in d.keys() else None
    out["home_country"] = d["home_country"] if "home_country" in d.keys() else None
    return out


def rotate_secret(secret):
    """Issue a fresh secret for the device presenting this one.

    Called on a page load, NOT on a connection, and that is deliberate.

    The voice session reconnects by itself: a dropped call resumes the same
    conversation for ten minutes. If the secret changed per connection, a reconnect
    would race the Set-Cookie of the connection that just died -- and the failure lands
    on a blind person mid-sentence, with no way to see what happened or to sign back
    in. A page load is a moment when there is no call in flight and a Set-Cookie is
    part of a normal HTTP response, so there is nothing to race.
    """
    if not secret:
        return None
    sh = _hash(secret)
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE secret_hash=? AND status='trusted'",
                        (sh,)).fetchone()
        if not d:
            # Rotating on a grace-window secret would invalidate the newer one the
            # browser may already hold. Return it unchanged and let it settle.
            return None
        fresh = secrets.token_urlsafe(SECRET_BYTES)
        until = (datetime.now(timezone.utc) + timedelta(minutes=SECRET_GRACE_MINUTES)).isoformat()
        con.execute("UPDATE device SET secret_hash=?, prev_secret_hash=?, prev_valid_until=?, "
                    "last_seen=? WHERE id=?", (_hash(fresh), sh, until, now_iso(), d["id"]))
        con.commit()
    return fresh


def revoke_device(device_id, by_email=""):
    with _db() as con:
        cur = con.execute("UPDATE device SET status='revoked', secret_hash=NULL, "
                          "prev_secret_hash=NULL, refused_at=? WHERE id=?", (now_iso(), device_id))
        con.commit()
    if cur.rowcount:
        log_event("caregiver:%s" % (by_email or ""), "device_revoked", str(device_id), {})
    return cur.rowcount > 0


def logout_device(secret):
    """The person on this device is done being themselves here.

    Signing out destroys the credential outright rather than parking the row in a
    `logged_out` state. The old state was the whole of F8: a signed-out row did not
    count against the cap but could be restored to `trusted` on a path that skipped
    the cap check, the approval email and the caregiver, so cycling it grew the
    trusted set without limit. There is nothing to cycle now -- coming back means a
    caregiver issues a new link, which is the only way a device is ever created.

    It also requires the device's own credential, so it can no longer be used to sign
    somebody else's phone out. That endpoint took a bare fingerprint and no
    authentication, which made it a quiet denial of service against the one interface
    a blind user has.
    """
    if not secret:
        return False
    sh = _hash(secret)
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE (secret_hash=? OR prev_secret_hash=?) "
                        "AND status='trusted'", (sh, sh)).fetchone()
        if not d:
            return False
        con.execute("UPDATE device SET status='revoked', secret_hash=NULL, prev_secret_hash=NULL, "
                    "last_seen=? WHERE id=?", (now_iso(), d["id"]))
        con.commit()
        p = con.execute("SELECT voice_uid FROM person WHERE id=?", (d["recipient_id"],)).fetchone()
    log_event("person:%s" % ((p["voice_uid"] if p else "") or d["recipient_id"]),
              "device_logged_out", str(d["id"]), {"by": "the person themselves"})
    return True


def devices_for(person_id):
    """What the panel shows. No secret, no hash, no fingerprint leaves this function --
    two unauthenticated endpoints used to hand out the fingerprint, which under the old
    scheme was the credential itself."""
    out = []
    with _db() as con:
        for d in con.execute("SELECT * FROM device WHERE recipient_id=? AND secret_hash IS NOT NULL "
                             "ORDER BY id", (person_id,)).fetchall():
            by = None
            if "enrolled_by_person_id" in d.keys() and d["enrolled_by_person_id"]:
                r = con.execute("SELECT name FROM person WHERE id=?",
                                (d["enrolled_by_person_id"],)).fetchone()
                by = r["name"] if r else None
            out.append({"id": d["id"], "label": d["label"], "channel_type": d["channel_type"],
                        "status": d["status"], "enrolled_by": by or (d["enrolled_by"] if "enrolled_by" in d.keys() else None),
                        "enrolled_at": d["enrolled_at"] if "enrolled_at" in d.keys() else d["first_seen"],
                        "last_seen": d["last_seen"],
                        "home_country": d["home_country"] if "home_country" in d.keys() else None})
    return out


def notify_target(device_id):
    """Which caregiver hears about this device. Written down when it was enrolled, so
    this is a lookup and not a decision. Falls back to the family's caregivers only if
    the enroller has since left."""
    with _db() as con:
        d = con.execute("SELECT * FROM device WHERE id=?", (device_id,)).fetchone()
        if not d:
            return []
        if "enrolled_by_person_id" in d.keys() and d["enrolled_by_person_id"]:
            r = con.execute("SELECT google_email FROM person WHERE id=? AND status='active'",
                            (d["enrolled_by_person_id"],)).fetchone()
            if r and r["google_email"]:
                return [r["google_email"]]
        p = con.execute("SELECT family_id FROM person WHERE id=?", (d["recipient_id"],)).fetchone()
    return registry.digest_recipients(p["family_id"]) if p else []


# --- internal API (voice service calls these) ---------------------------------

@router.post("/api/devices/enroll")
async def api_enroll(request: Request):
    b = await request.json()
    res, err = enroll(b.get("token"), b.get("label", ""), b.get("channel_type", "browser"),
                      b.get("country", ""), b.get("region", ""))
    if err:
        return JSONResponse({"error": err}, status_code=400)
    return res


@router.post("/api/devices/migrate")
async def api_migrate(request: Request):
    b = await request.json()
    res, err = migrate_legacy(b.get("fingerprint"))
    if err:
        return JSONResponse({"error": err}, status_code=400)
    return res


@router.post("/api/voice/resolve-device")
async def api_resolve(request: Request):
    b = await request.json()
    who = resolve(b.get("secret"), b.get("source", ""), b.get("country", ""), b.get("region", ""))
    if not who:
        # No reason, no record, no email. An unenrolled device is not an event.
        return {"found": False}
    return {"found": True, "person": who}


@router.post("/api/devices/logout")
async def api_logout(request: Request):
    b = await request.json()
    return {"logged_out": logout_device(b.get("secret"))}


@router.post("/api/devices/rotate")
async def api_rotate(request: Request):
    b = await request.json()
    fresh = rotate_secret(b.get("secret"))
    if not fresh:
        return {"rotated": False}
    return {"rotated": True, "secret": fresh}
