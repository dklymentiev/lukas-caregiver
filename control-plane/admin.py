# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""lukas-cp caregiver admin -- Etap 5 sub-2 (task #2756).

Google OAuth login for caregivers + a thin admin panel over the registry, served
by cp behind traefik at https://staging.lukas.example.org/admin. Server-side OAuth
(authorization-code) flow; signed httponly session cookie; email invites via the
Hestia SMTP sender info@lukas.example.org. Only the Google-verified email is trusted.

Env (from cp .env, populated from secrets-cli):
  LUKAS_GOOGLE_CLIENT_ID / LUKAS_GOOGLE_CLIENT_SECRET
  ADMIN_BASE_URL           e.g. https://staging.lukas.example.org/admin
  ADMIN_SESSION_SECRET     signing key for state + session
  SMTP_HOST/PORT/USER/PASS/FROM
"""
import html
import ipaddress
import json
import os
import re
import smtplib
import ssl
import urllib.parse
from email.message import EmailMessage

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

import registry  # reuse registry DB + onboarding
import memory    # recipient status notes (summaries + acute facts)
import enroll    # device enrollment links + server-issued device credentials

router = APIRouter()

CLIENT_ID = os.environ.get("LUKAS_GOOGLE_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("LUKAS_GOOGLE_CLIENT_SECRET", "")
BASE_URL = os.environ.get("ADMIN_BASE_URL", "").rstrip("/")
REDIRECT_URI = f"{BASE_URL}/auth/google/callback"
# Multi-host: the same cp serves the admin panel on more than one domain
# (staging.lukas.example.org + lukas.example.org). Derive the base/redirect from the request
# Host, but ONLY for whitelisted hosts (Google also validates redirect_uri).
ALLOWED_ADMIN_HOSTS = set(h.strip() for h in os.environ.get(
    "ADMIN_HOSTS", "").split(",") if h.strip())

def _base(request):
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    proto = (request.headers.get("x-forwarded-proto") or "https").split(",")[0].strip()
    if host in ALLOWED_ADMIN_HOSTS:
        return f"{proto}://{host}/admin"
    return BASE_URL

def _redirect(request):
    return f"{_base(request)}/auth/google/callback"
SECRET = os.environ.get("ADMIN_SESSION_SECRET", "").strip()
if not SECRET or SECRET == "dev-insecure-change-me":
    # This signs the caregiver session cookie and the OAuth state. A default here
    # means anyone who has read the source can mint a caregiver session.
    raise RuntimeError(
        "ADMIN_SESSION_SECRET is unset. Generate one (e.g. `openssl rand -hex 32`) "
        "and set it before starting the control plane."
    )
SMTP = {k: os.environ.get(f"SMTP_{k}", d) for k, d in
        (("HOST", ""), ("PORT", "587"),
         ("USER", ""), ("PASS", ""), ("FROM", ""))}

_state = URLSafeTimedSerializer(SECRET, salt="oauth-state")
_session = URLSafeTimedSerializer(SECRET, salt="session")

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO = "https://www.googleapis.com/oauth2/v3/userinfo"


# --- session helpers ----------------------------------------------------------

def _set_session(resp, email):
    tok = _session.dumps({"email": email})
    resp.set_cookie("lukas_admin", tok, httponly=True, secure=True, samesite="lax",
                    max_age=7 * 24 * 3600, path="/admin")


def _get_email(request: Request):
    tok = request.cookies.get("lukas_admin")
    if not tok:
        return None
    try:
        return _session.loads(tok, max_age=7 * 24 * 3600).get("email")
    except (BadSignature, SignatureExpired):
        return None


# --- OAuth flow ---------------------------------------------------------------

@router.get("/admin/ping")
def ping(request: Request):
    return {"status": "ok", "service": "lukas-cp-admin", "base": _base(request)}


@router.get("/admin/auth/google")
def auth_google(request: Request, invite: str = ""):
    """Redirect to Google. state carries a nonce (echoed in a cookie for CSRF)
    and an optional invite token so accepting an invite lands the caregiver in
    the right family."""
    nonce = os.urandom(12).hex()
    state = _state.dumps({"n": nonce, "invite": invite})
    params = {
        "client_id": CLIENT_ID, "redirect_uri": _redirect(request), "response_type": "code",
        "scope": "openid email profile", "state": state,
        "access_type": "online", "prompt": "select_account",
    }
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{urllib.parse.urlencode(params)}")
    resp.set_cookie("oauth_nonce", nonce, httponly=True, secure=True, samesite="lax",
                    max_age=600, path="/admin")
    return resp


@router.get("/admin/auth/google/callback")
async def auth_callback(request: Request, code: str = "", state: str = ""):
    if not code or not state:
        return JSONResponse({"error": "missing code/state"}, status_code=400)
    try:
        st = _state.loads(state, max_age=600)
    except (BadSignature, SignatureExpired):
        return JSONResponse({"error": "bad state"}, status_code=400)
    if st.get("n") != request.cookies.get("oauth_nonce"):
        return JSONResponse({"error": "state/nonce mismatch"}, status_code=400)

    async with httpx.AsyncClient(timeout=15) as c:
        tok = await c.post(GOOGLE_TOKEN, data={
            "code": code, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "redirect_uri": _redirect(request), "grant_type": "authorization_code"})
        if tok.status_code != 200:
            return JSONResponse({"error": "token exchange failed"}, status_code=400)
        access = tok.json().get("access_token")
        ui = await c.get(GOOGLE_USERINFO, headers={"Authorization": f"Bearer {access}"})
    info = ui.json()
    email = (info.get("email") or "").strip().lower()
    if not email or not info.get("email_verified", True):
        return JSONResponse({"error": "no verified email"}, status_code=400)

    # Accept an invite if one rode along in state.
    invite = st.get("invite")
    if invite:
        registry.bind_caregiver_by_invite(invite, email, info.get("name") or email.split("@")[0])

    resp = RedirectResponse(_base(request), status_code=302)
    _set_session(resp, email)
    resp.delete_cookie("oauth_nonce", path="/admin")
    return resp


@router.post("/admin/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("lukas_admin", path="/admin")
    return resp


@router.get("/admin/api/me")
def me(request: Request):
    email = _get_email(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    return {"email": email, **registry.caregiver_context(email)}


# --- invite (create + email) --------------------------------------------------

@router.post("/admin/api/families/{family_id}/invite")
async def panel_invite(family_id: str, request: Request):
    email = _get_email(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    if not registry.caregiver_in_family(email, family_id):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json()
    to = (b.get("email") or "").strip().lower()
    if not to:
        return JSONResponse({"error": "email required"}, status_code=400)
    token = registry.make_invite(family_id, to)
    if token is None:
        return JSONResponse({"error": "unknown family"}, status_code=404)
    link = f"{_base(request)}/auth/google?invite={token}"
    sent = _send_invite_email(to, link)
    return {"token": token, "email_sent": sent, "link": link}


def _send_email(to, subject, body):
    if not SMTP["PASS"] or not to:
        return False
    # Reserved domains (RFC 2606, RFC 6761) exist in order never to route. A message to one
    # can only come back as a bounce, and the bounce goes to the envelope sender, which for
    # this service forwards to a person's inbox. On 2026-07-30 that turned a night of test
    # data into ninety-four messages in an hour. Refused here rather than at each caller:
    # the digest was already filtering its recipient list and a message still got out,
    # because not every one of the seven callers goes through that list.
    if not registry.deliverable(to):
        print(f"[admin] refused mail to a reserved test domain: {to}")
        return False
    msg = EmailMessage()
    msg["From"] = SMTP["FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(SMTP["HOST"], int(SMTP["PORT"]), timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(SMTP["USER"], SMTP["PASS"])
            s.send_message(msg)
        return True
    except Exception as e:
        print(f"[admin] email to {to} failed: {type(e).__name__}: {e}")
        return False


_OPS_LAST = {}      # subject -> (when it last went out, how many were swallowed since)
_OPS_WINDOW_S = 300


@router.post("/api/ops/notify")
async def ops_notify(request: Request):
    """Operational notice from a service: she connected, or something failed.

    Not a caregiver-facing feature and deliberately not in the panel: this is for whoever
    keeps the thing running. Silence is the failure mode being fixed here, so the address
    is configuration (LUKAS_OPS_EMAIL) and an unset address simply means nobody asked to
    be told.
    """
    import time as _t
    to = os.environ.get("LUKAS_OPS_EMAIL", "").strip()
    if not to:
        return {"sent": False, "reason": "no LUKAS_OPS_EMAIL configured"}
    b = await request.json()
    subject = (b.get("subject") or "Lukas").strip()[:120]
    body = (b.get("body") or "").strip()[:4000]
    now = _t.time()
    last, swallowed = _OPS_LAST.get(subject, (0.0, 0))
    if now - last < _OPS_WINDOW_S:
        _OPS_LAST[subject] = (last, swallowed + 1)
        return {"sent": False, "reason": "rate limited", "swallowed": swallowed + 1}
    if swallowed:
        body += "\n\n(%d more of these were swallowed in the last %d minutes.)" % (
            swallowed, _OPS_WINDOW_S // 60)
    _OPS_LAST[subject] = (now, 0)
    return {"sent": _send_email(to, subject, body)}


def _send_invite_email(to, link):
    return _send_email(to, "You have been invited to care for a family member on Lukas",
                       "Hello,\n\nYou have been invited to help care for a family member using "
                       "Lukas, a warm voice companion.\n\nAccept the invitation and sign in with "
                       f"Google:\n{link}\n\nIf you did not expect this, you can ignore this email.\n")


# --- status + daily digest ("как там мама") -----------------------------------

def _recipient_status(rid):
    vuid = registry.recipient_voice_uid(rid)
    if not vuid:
        return {"last_call": None, "calls_7d": 0, "latest_summary": "", "notable": []}
    from datetime import datetime, timezone, timedelta
    sess = registry.sessions_for(vuid, 50)
    wk = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    calls7 = sum(1 for s in sess if (s.get("started") or "") >= wk)
    notes = memory.status_notes(vuid)
    last = sess[0] if sess else None
    return {"last_call": ({"when": last["started"], "turns": last["turns"], "session_id": last["session_id"]}
                          if last else None),
            "calls_7d": calls7, "latest_summary": notes["latest_summary"], "notable": notes["notable"]}


def _build_digest(fid):
    d = registry.family_detail(fid)
    if not d:
        return None
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = [f"Daily update for {d['family']['name']} — {today}", ""]
    recips = [p for p in d["persons"] if p.get("is_care_recipient")]
    if not recips:
        out.append("No care recipients set up yet.")
    for p in recips:
        vuid = p.get("voice_uid")
        sess = registry.sessions_for(vuid, 50) if vuid else []
        today_calls = [s for s in sess if (s.get("started") or "").startswith(today)]
        notes = memory.status_notes(vuid) if vuid else {"latest_summary": "", "notable": []}
        out.append(f"{p['name']}:")
        if today_calls:
            out.append(f"  {len(today_calls)} call(s) today; last around {today_calls[0]['started'][11:16]} UTC.")
        else:
            out.append("  No calls today.")
        if notes["latest_summary"]:
            out.append(f"  Recent: {notes['latest_summary']}")
        if notes["notable"]:
            out.append("  Worth a look: " + "; ".join(notes["notable"]))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _send_digest(fid):
    text = _build_digest(fid)
    if text is None:
        return {"error": "unknown family"}
    fam = registry.family_detail(fid)["family"]["name"]
    sent = [e for e in registry.digest_recipients(fid)
            if _send_email(e, f"Daily update from Lukas — {fam}", text)]
    return {"sent": sent, "count": len(sent)}


def send_all_digests():
    """Cron entry: build + send the daily digest for every family. Idempotent to
    re-run (it just sends the current snapshot); logs a per-family count."""
    total = 0
    for fid in registry.all_families():
        # A household with nobody in it has nothing to report. The digest for one used to go
        # out anyway, carrying the line "No care recipients set up yet" to whoever was listed.
        try:
            persons = registry.family_detail(fid)["persons"]
            if not any(p.get("is_care_recipient") and p.get("status") == "active" for p in persons):
                print(f"[digest] {fid}: no active care recipient, skipped")
                continue
        except Exception as _fe:
            print(f"[digest] {fid}: could not read the family ({type(_fe).__name__}), skipped")
            continue
        r = _send_digest(fid)
        n = r.get("count", 0)
        total += n
        print(f"[digest] {fid}: sent {n}")
    print(f"[digest] done, {total} email(s) total")
    return total


@router.get("/admin/api/recipients/{rid}/status")
def admin_status(rid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return _recipient_status(rid)


@router.get("/admin/api/families/{fid}/digest")
def admin_digest(fid: str, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    if not registry.caregiver_in_family(email, fid):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    text = _build_digest(fid)
    if text is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"digest": text}


@router.post("/admin/api/families/{fid}/digest/send")
def admin_digest_send(fid: str, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    if not registry.caregiver_in_family(email, fid):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return _send_digest(fid)


# --- authed panel CRUD (a caregiver only sees/manages families they belong to)

def _auth(request):
    return _get_email(request)


@router.post("/admin/api/families")
async def admin_create_family(request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    fid = registry.new_family(name, b.get("timezone", ""), b.get("language", ""))
    registry.link_caregiver(fid, email, b.get("caregiver_name") or "")
    return {"family_id": fid}


@router.get("/admin/api/families/{fid}")
def admin_get_family(fid: str, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    if not registry.caregiver_in_family(email, fid):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    d = registry.family_detail(fid)
    if d is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return d


@router.post("/admin/api/families/{fid}/recipients")
async def admin_add_recipient(fid: str, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    if not registry.caregiver_in_family(email, fid):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    return registry.add_recipient(fid, name, b.get("relation", ""), b.get("language", ""))


@router.post("/admin/api/devices/{device_id}/revoke")
def admin_revoke_device(device_id: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_device(device_id)
    if fam is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    # enroll.revoke_device, not registry's: revoking has to destroy the credential, not
    # only flip a status. A row whose secret survives is a row somebody can still use.
    ok = enroll.revoke_device(device_id, email)
    return {"id": device_id, "status": "revoked", "ok": ok}


# --- device enrollment (the panel side) --------------------------------------

def _enroll_base(request):
    """Where the enrollment link points: the voice service she actually opens, which is
    a different host from the panel. Explicit configuration wins; otherwise the panel's
    own host without the /admin suffix, which is right for a single-host deployment."""
    cfg = os.environ.get("ENROLL_BASE_URL", "").strip().rstrip("/")
    if cfg:
        return cfg
    b = _base(request)
    return b[:-len("/admin")] if b.endswith("/admin") else b


def _person_family(pid):
    with registry._db() as con:
        r = con.execute("SELECT family_id FROM person WHERE id=? AND status='active'",
                        (pid,)).fetchone()
    return r["family_id"] if r else None


@router.post("/admin/api/persons/{pid}/enroll-link")
async def admin_issue_enroll_link(pid: int, request: Request):
    """Mint a one-time enrollment link for a person in my family.

    The link comes back in the response for the caregiver to copy, and that is the only
    place it ever exists in readable form: this service does not email it, message it,
    or store it. Whoever needs it takes it from here and passes it on by whatever means
    they already trust -- their choice, and therefore not a copy of the credential we
    are answerable for.
    """
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = _person_family(pid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    ttl = b.get("ttl_hours") or enroll.ENROLL_TTL_HOURS
    try:
        ttl = int(ttl)
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad ttl"}, status_code=400)
    if ttl not in enroll.ENROLL_TTL_CHOICES:
        return JSONResponse({"error": "ttl must be one of %s" % (enroll.ENROLL_TTL_CHOICES,)},
                            status_code=400)
    token, info = enroll.issue_token(pid, email, ttl)
    if not token:
        return JSONResponse({"error": info}, status_code=409 if info == "cap reached" else 400)
    return {"url": "%s/enroll/%s" % (_enroll_base(request), token),
            "expires_at": info["expires_at"], "ttl_hours": info["ttl_hours"],
            "person_name": info["person_name"],
            "ttl_choices": list(enroll.ENROLL_TTL_CHOICES)}


@router.post("/admin/api/families/{family_id}/me")
async def admin_set_my_name(family_id: str, request: Request):
    """The caregiver's own display name, in their own words.

    It is not decoration: this is the name the people they look after hear. Lukas
    signs an announce with it and every message they send is attributed to it, so
    until now a grandmother was being told that a login had left her a message."""
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    me_person = registry.caregiver_person_in_family(email, family_id)
    if not me_person:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    registry.set_person_name(me_person["id"], name)
    return {"ok": True, "name": name[:60]}


@router.post("/admin/api/families/{family_id}/voice-link")
async def admin_self_voice_link(family_id: str, request: Request):
    """Enroll the caregiver's OWN browser and hand back the link that opens it.

    The panel session already establishes who this is, so there is no reason to make
    them copy a setup link to themselves and paste it into the same browser. This is
    the ordinary enrollment path, spent immediately by the browser that asked for it:
    the credential still only ever lands in the device that will use it, it still
    counts against that person's device cap, and it is revocable from this panel like
    any other. The TTL is an hour because nothing here needs to survive the click.
    """
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    me_person = registry.caregiver_person_in_family(email, family_id)
    if not me_person:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    token, info = enroll.issue_token(me_person["id"], email, 1)
    if not token:
        return JSONResponse({"error": info}, status_code=409 if info == "cap reached" else 400)
    return {"url": "%s/enroll/%s" % (_enroll_base(request), token),
            "person_name": info["person_name"]}


@router.get("/admin/api/persons/{pid}/devices")
def admin_list_devices(pid: int, request: Request):
    """Her devices as the caregiver sees them: what it is, who set it up, when it last
    called. No secret and no fingerprint -- there is nothing here worth stealing."""
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = _person_family(pid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return {"devices": enroll.devices_for(pid),
            "outstanding_links": enroll.outstanding_tokens(pid),
            "cap": registry.MAX_TRUSTED_DEVICES}


@router.post("/admin/api/persons/{pid}/enroll-links/revoke")
def admin_revoke_enroll_links(pid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = _person_family(pid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return {"revoked": enroll.revoke_tokens_for(pid, email)}


@router.get("/admin/api/recipients/{rid}/sessions")
def admin_sessions(rid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    vuid = registry.recipient_voice_uid(rid)
    return {"sessions": registry.sessions_for(vuid) if vuid else []}


@router.get("/admin/api/sessions/{sid}/turns")
def admin_session_turns(sid: str, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.session_family(sid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return {"turns": registry.session_turns(sid)}


# --- family message delivery (internal; called by the voice fork) ------------

@router.post("/api/family/message")
async def family_message(request: Request):
    """Deterministic family-message delivery (replaces the ops/Telegram hardcode).
    A care recipient asks to tell a family member something; we resolve the named
    caregiver in HER family, store it in their panel inbox, and email them.
    No auth (internal network). No Flint, no hardcoded chat."""
    b = await request.json()
    vuid = (b.get("voice_uid") or b.get("identity") or "").strip()
    to_name = (b.get("to") or "").strip()
    text = (b.get("text") or b.get("message") or "").strip()
    rec = registry.recipient_by_voice_uid(vuid) if vuid else None
    if not rec or not text:
        return {"delivered": False}
    # resolve by name; if no name match, fall back to all family caregivers (never lose it)
    targets = registry.caregivers_in_family(rec["family_id"], to_name)
    if not targets:
        targets = registry.caregivers_in_family(rec["family_id"])
    if not targets:
        return {"delivered": False, "reason": "no caregivers"}
    # A message and a request to be called are not the same email. "Мама передала: я
    # записалась к врачу" can wait until evening; "мама хочет поговорить" is a person
    # asking for you, and burying it in the same wording gets it read as an FYI.
    if (b.get("kind") or "message") == "callback":
        subject = f"[Lukas] {rec['name']} would like you to call her"
        body = (f"{rec['name']} asked Lukas to let you know that she would like to talk to you.\n\n"
                + (f"  In her words: \"{text}\"\n\n" if text else "")
                + "Lukas cannot connect the two of you directly yet, so please call or message her "
                  "when you can.\n\nIt is also in your Lukas panel inbox.\n")
    else:
        subject = f"[Lukas] New message from {rec['name']}"
        body = (f"{rec['name']} asked Lukas to pass this to you:\n\n  \"{text}\"\n\n"
                "You can also see it in your Lukas panel inbox.\n")
    delivered = []
    for cg in targets:
        registry.post_message(rec["family_id"], rec["id"], cg["id"], text,
                              kind=(b.get("kind") or "message"))
        if cg["email"]:
            _send_email(cg["email"], subject, body)
        delivered.append(cg["name"])
    # The event records THAT a message went out and to whom, not what was in it.
    # events is the one table the retention purge and the per-conversation delete both
    # leave alone, on purpose -- an audit trail has to survive the deletion it records.
    # That makes it the wrong place for her words: anything put here outlives every
    # promise made to her about how long speech is kept.
    registry.log_event(f"recipient:{vuid}", "family_message", "",
                       {"to": to_name, "delivered": delivered, "chars": len(text)})
    return {"delivered": True, "to": delivered}


@router.get("/admin/api/inbox")
def admin_inbox(request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    msgs = registry.inbox_for_email(email)
    return {"messages": msgs, "unread": sum(1 for m in msgs if not m.get("read_at"))}


@router.get("/admin/api/outbox")
def admin_outbox(request: Request):
    """What this caregiver has sent. There was no way to see this before -- the panel
    could show what arrived and nothing about what went out."""
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    return {"messages": registry.outbox_for_email(email)}


@router.post("/admin/api/inbox/{mail_id}/read")
def admin_inbox_read(mail_id: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    ok = False
    for pid in registry.person_ids_for_email(email):
        ok = registry.mark_message_read(mail_id, pid) or ok
    return {"ok": ok}


@router.get("/admin/api/recipients/{rid}/messages")
def admin_recipient_messages(rid: int, request: Request):
    """Her mailbox, as her caregiver sees it: what she was sent and what she sent.

    The outbox half is the point. She is the person least able to remember that she
    asked for something to be passed on, and until now nothing anywhere could show
    her -- or anyone -- that she had."""
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam or not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return {"inbox": registry.inbox_for_person(rid, 30),
            "outbox": registry.outbox_for_person(rid, 30)}


@router.get("/api/family/turns")
def family_turns(voice_uid: str = "", limit: int = 40):
    """Internal (honesty test / debug): recent voice turns for a recipient."""
    if not voice_uid:
        return {"turns": []}
    return {"turns": registry.recent_turns(voice_uid, limit)}


@router.post("/api/consent")
async def record_consent_ep(request: Request):
    """Voice fork records a recipient's spoken consent disclosure (internal)."""
    b = await request.json()
    vuid = (b.get("voice_uid") or b.get("identity") or "").strip()
    text = (b.get("text") or "").strip()
    if not vuid:
        return JSONResponse({"error": "voice_uid required"}, status_code=400)
    version = (b.get("version") or "").strip()
    # "No" is an answer and must not be stored the way agreement is: consent_disclosed
    # stays 0, so nothing downstream can read a refusal as permission. What survives is
    # the fact that she was asked and declined, in events -- the one table the retention
    # purge and the per-conversation delete both leave alone. Her words are not copied
    # there, for the same reason they are not copied there on the yes path.
    if (b.get("decision") or "granted").strip().lower() == "declined":
        registry.log_event(f"recipient:{vuid}", "consent_declined", "",
                           {"chars": len(text), "version": version})
        return {"recorded": False, "declined": True}
    res = registry.record_consent(vuid, text, version)
    if res is None:
        return {"recorded": False}
    if not res.get("already"):
        # Her spoken answer is already kept verbatim in person.consent_text, which the
        # export reads back to her and which deletion reaches. A second copy here would
        # be the one nothing ever removes.
        registry.log_event(f"recipient:{vuid}", "consent_recorded", "",
                           {"chars": len(text), "version": version})
    return {"recorded": True, "already": res.get("already", False)}


@router.delete("/admin/api/recipients/{rid}/data")
def admin_erase_data(rid: int, request: Request):
    """Caregiver 'delete all data' -> crypto-erase the recipient's memory .db."""
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    vuid = registry.recipient_voice_uid(rid)
    if not vuid:
        return {"erased": False}
    guid = memory.guid_for_uid(vuid)
    # In-process, not an HTTP call to ourselves.
    #
    # This used to be `httpx.delete("http://localhost:8000/api/memory/...")` with no
    # headers. Once every route was classified, that path became SERVICE and the guard
    # answered its own service 401 -- so the family database was never unlinked. The
    # handler did not look: it returned {"erased": True} regardless and wrote a
    # `data_erased` event. The caregiver was told the data was gone, the audit trail
    # agreed with her, and the file was still on disk. A service that has to
    # authenticate to itself will eventually forget to; not making the call at all is
    # the fix that cannot rot.
    try:
        detail = memory.api_erase(guid)
    except Exception as e:
        return JSONResponse({"error": type(e).__name__}, status_code=500)
    # Her memory document is one of three places her words live. The other two are in
    # this control plane's own database and were never touched here: the verbatim
    # transcripts in voice_turns, and everything she sent or was sent in message.
    stores = registry.erase_person_data(rid, vuid)

    # The answer follows from what happened, not from reaching the end of the function.
    # "Erased" now means all three are gone, verified by reading them back -- not that
    # the memory file was unlinked and the rest was never looked at.
    removed = (bool(isinstance(detail, dict) and detail.get("removed"))
               and stores["turns_left"] == 0 and stores["messages_left"] == 0)
    registry.log_event(f"recipient:{vuid}", "data_erased", "",
                       {"by": email, "removed": removed,
                        "turns": stores["turns_removed"], "messages": stores["messages_removed"],
                        "family": (detail or {}).get("erased") if isinstance(detail, dict) else None})
    return {"erased": removed,
            "detail": {**(detail if isinstance(detail, dict) else {}), **stores}}


@router.post("/admin/api/recipients/{rid}/announce")
async def admin_announce(rid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json()
    text = (b.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    vuid = registry.recipient_voice_uid(rid)
    if not vuid:
        return {"ok": False}
    # No name set yet -> one neutral word, never the login. The SAME word the panel
    # and the message store use for an end with no name: two phrasings for one state
    # is how the stores that were just merged started drifting apart.
    sender = registry.caregiver_name(email, fam) or registry.GONE_LABEL
    cg = registry.caregiver_person_in_family(email, fam)
    mid = registry.post_message(fam, cg["id"], rid, text) if cg else None
    memory.enqueue_announce(vuid, text, source=sender, category="caregiver", message_id=mid)
    registry.log_event(f"recipient:{vuid}", "announce_queued", "", {"by": email, "chars": len(text)})
    return {"ok": True, "source": sender, "message_id": mid}


@router.get("/admin/api/recipients/{rid}/announces")
def admin_list_announces(rid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam or not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    vuid = registry.recipient_voice_uid(rid)
    return {"pending": memory.pending_announces(vuid) if vuid else []}


VOICE_CHOICES = ["Aoede", "Kore", "Leda", "Charon", "Fenrir", "Puck", "Orus"]
MODEL_CHOICES = [
    ["gemini-3.1-flash-live-preview", "3.1 flash live (default, fast)"],
    ["gemini-2.5-flash-native-audio-latest", "2.5 native audio (warmer voice)"],
    ["gemini-3.5-live-translate-preview", "3.5 live translate (best for translation)"],
]
_MODEL_IDS = [m[0] for m in MODEL_CHOICES]


@router.get("/admin/api/choices")
def admin_choices(request: Request):
    if not _auth(request):
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    return {"voices": VOICE_CHOICES, "models": MODEL_CHOICES}


@router.post("/admin/api/recipients/{rid}/prefs")
async def admin_set_prefs(rid: int, request: Request):
    email = _auth(request)
    if not email:
        return JSONResponse({"error": "not authenticated"}, status_code=401)
    fam = registry.family_of_recipient(rid)
    if not fam:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not registry.caregiver_in_family(email, fam):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    b = await request.json()
    voice = b.get("voice")
    model = b.get("model")
    if voice is not None and voice not in VOICE_CHOICES:
        return JSONResponse({"error": "bad voice"}, status_code=400)
    if model is not None and model not in _MODEL_IDS:
        return JSONResponse({"error": "bad model"}, status_code=400)
    registry.set_recipient_prefs(rid, voice=voice, model=model)
    return {"ok": True, "voice": voice, "model": model}


# --- break-glass safety alert (internal; called by the voice fork) -----------


def _describe_device(ip, ua):
    """Turn an address and a user agent into something a daughter can judge.

    "A device you have not seen" is not a question anyone can answer; "an iPhone,
    Munich, Germany" is. The city comes from a public lookup: approximate, and it
    does send her address to a third party -- a real cost, accepted because the
    alternative is a caregiver approving or refusing blind. GEOIP_LOOKUP=off keeps
    the address local and the email then shows the raw IP."""
    u = (ua or "").lower()
    if "iphone" in u:
        what = "iPhone"
    elif "ipad" in u:
        what = "iPad"
    elif "android" in u:
        what = "Android phone"
    elif "macintosh" in u or "mac os" in u:
        what = "Mac"
    elif "windows" in u:
        what = "Windows computer"
    elif u:
        what = "browser"
    else:
        what = "unknown device"
    # Only an address that is really an address gets used, displayed, or sent
    # anywhere. It arrives from the client's own forwarding header, so an unvalidated
    # value is a sentence the person being judged got to write in the email that judges
    # them -- and it was also interpolated straight into a third-party URL.
    try:
        ipaddress.ip_address((ip or "").strip())
        clean_ip = ip.strip()
    except ValueError:
        clean_ip = ""
    where = clean_ip or "unknown"
    if clean_ip and os.environ.get("GEOIP_LOOKUP", "off").strip().lower() in ("on", "1", "true", "yes"):
        try:
            r = httpx.get("http://ip-api.com/json/%s?fields=status,country,city"
                          % urllib.parse.quote(clean_ip, safe=""), timeout=4)
            d = r.json() if r.status_code == 200 else {}
            if d.get("status") == "success":
                # The lookup's own answer, not the caller's text.
                _place = ", ".join(str(x) for x in (d.get("city"), d.get("country")) if x)
                where = re.sub(r"[^\w ,.\-]", "", _place)[:60] or clean_ip
        except Exception:
            pass
    return where, what

@router.post("/api/devices/request-approval")
async def device_request_approval(request: Request):
    """A new device wants to carry the recipient's identity. Ask her family, by
    email, with one click each way.

    WHY email and not just the panel: this is a yes/no question about her mother's
    account, and a caregiver should not have to go looking for a screen to answer
    it. Before this, whoever spoke the audio phrase simply BECAME her, permanently,
    from any device -- one recipient accumulated 31 trusted devices in an evening
    and nobody was ever asked."""
    b = await request.json()
    vuid = (b.get("voice_uid") or "").strip()
    fp = (b.get("fingerprint") or "").strip()
    rec = registry.recipient_by_voice_uid(vuid) if vuid else None
    if not rec or not fp:
        return {"asked": 0}
    dev = registry.device_by_fingerprint(rec["id"], fp)
    if not dev or dev.get("status") != "pending":
        return {"asked": 0}
    ip = (b.get("ip") or "").strip()
    ua = (b.get("ua") or "").strip()
    where, what = _describe_device(ip, ua)
    registry.device_seen_from(dev["id"], ip, ua, where)
    tok = registry.device_pending_token(dev["id"])
    # The caller's own host, passed by the voice fork: a device seen on lukas.example.org must
    # be approved on lukas.example.org. Untrusted input, so it is honoured only for whitelisted
    # hosts, exactly like the OAuth redirect.
    _host = (b.get("host") or "").split(",")[0].strip().lower()
    _base_url = ("https://%s/admin" % _host) if _host in ALLOWED_ADMIN_HOSTS else BASE_URL
    approve = f"{_base_url}/device/approve?token={tok}"
    refuse = f"{_base_url}/device/refuse?token={tok}"
    subject = f"[Lukas] New device for {rec['name']} -- is this her?"
    from datetime import datetime as _dt, timezone as _tz
    _when = _dt.now(_tz.utc).strftime("%d %B, %H:%M UTC")
    # A second request for a device already refused is a different question: the
    # caregiver is being asked to reverse their own decision, and they cannot do that
    # sensibly unless the email says so.
    _again = ("\nNOTE: you refused this same device on %s. It is asking again.\n"
              % str(dev.get("refused_at") or "")[:16].replace("T", " ")) if dev.get("refused_at") else ""
    body = (f"Someone signed in as {rec['name']} from a device Lukas has not seen before.\n"
            f"{_again}\n"
            f"  Device:   {what}\n"
            f"  Where:    {where}\n"
            f"  When:     {_when}\n\n"
            f"If that was her, on her own phone or computer, approve it:\n  {approve}\n\n"
            f"If it was not, refuse it and she stays protected:\n  {refuse}\n\n"
            "Until you choose, that device cannot use Lukas as her.\n"
            "The links work once and expire in 48 hours.\n")
    targets = registry.digest_recipients(rec["family_id"])
    if not targets:
        # Nobody to ask. This is not a mode the product runs in -- a caregiver is who
        # creates the account, holds the panel and pays, so a recipient without one is
        # a broken record. Raise it as a fault; the voice side lets her talk anyway,
        # because we broke it and she would be the one left with no way to reach
        # anyone.
        registry.log_event(f"recipient:{vuid}", "FAULT_recipient_without_caregiver",
                           fp[:16], {"recipient": rec["name"], "family": rec["family_id"]})
        print("[FAULT] recipient %s (%s) has no caregiver to approve a device"
              % (rec["name"], rec["family_id"]), flush=True)
        return {"asked": 0, "no_caregivers": True}
    sent = [e for e in targets if _send_email(e, subject, body)]
    registry.log_event(f"recipient:{vuid}", "device_approval_requested", fp[:16], {"asked": sent})
    return {"asked": len(sent)}


def _decision_page(text):
    return HTMLResponse(
        "<html><body style='font-family:system-ui;max-width:34rem;margin:4rem auto;"
        "line-height:1.5'><h2>Lukas</h2><p>%s</p></body></html>" % text)


async def _form_token(request):
    """Read the one field the confirmation form posts.

    Deliberately not request.form(): that pulls in a multipart parser for a single
    urlencoded value, and the version pinned here carries a published advisory."""
    body = (await request.body()).decode("utf-8", "replace")
    return urllib.parse.parse_qs(body).get("token", [""])[0]


def _confirm_page(token, approve):
    """What the emailed link opens: a page that asks, and a button that decides.

    Nothing here changes anything. A mail scanner, a link preview or a prefetch fetches
    this page and the device is left exactly as it was, still waiting for a person.
    """
    what = "approve" if approve else "refuse"
    verb = "Approve this device" if approve else "Refuse this device"
    return HTMLResponse(
        "<html><body style='font-family:system-ui;max-width:34rem;margin:4rem auto;"
        "line-height:1.5'><h2>Lukas</h2>"
        "<p>Someone is trying to reach you from a device that has not been used before. "
        "Do you want to %s?</p>"
        "<form method='post' action='/admin/device/%s'>"
        "<input type='hidden' name='token' value='%s'>"
        "<button type='submit' style='font-size:1rem;padding:.6rem 1.2rem'>%s</button>"
        "</form>"
        "<p style='color:#666;font-size:.9rem'>Nothing has changed yet. This page only "
        "asks; the button decides.</p></body></html>"
        % (what, what, html.escape(token, quote=True), verb))


@router.get("/admin/device/approve", response_class=HTMLResponse)
@router.get("/device/approve", response_class=HTMLResponse)  # alias: links already emailed
def device_approve_confirm(token: str = ""):
    return _confirm_page(token, True)


@router.get("/admin/device/refuse", response_class=HTMLResponse)
@router.get("/device/refuse", response_class=HTMLResponse)  # alias: links already emailed
def device_refuse_confirm(token: str = ""):
    return _confirm_page(token, False)


@router.post("/admin/device/approve", response_class=HTMLResponse)
@router.post("/device/approve", response_class=HTMLResponse)
async def device_approve(request: Request):
    token = await _form_token(request)
    res = registry.device_decide(token, True)
    if not res:
        prior = registry.token_verdict(token)
        if prior and prior["outcome"] == "approved":
            return _decision_page("Already done. That device was approved for %s, and it "
                                  "still is. You can take it back at any time from the "
                                  "Lukas panel." % prior["name"])
        if prior and prior["outcome"] == "refused":
            return _decision_page("You refused that device earlier, so it cannot be used "
                                  "as %s. If that was a mistake, approve it from the Lukas "
                                  "panel." % prior["name"])
        return _decision_page("This link has expired. Nothing was changed: if she is still "
                              "trying to reach you from that device, she will ask again on "
                              "her next call and a fresh link will arrive.")
    return _decision_page("Approved. That device can now be used by %s.<br><br>"
                          "You can take it back at any time from the Lukas panel."
                          % res["name"])


@router.post("/admin/device/refuse", response_class=HTMLResponse)
@router.post("/device/refuse", response_class=HTMLResponse)
async def device_refuse(request: Request):
    token = await _form_token(request)
    res = registry.device_decide(token, False)
    if not res:
        prior = registry.token_verdict(token)
        if prior and prior["outcome"] == "refused":
            return _decision_page("Already done. That device was refused and cannot be "
                                  "used as %s." % prior["name"])
        if prior and prior["outcome"] == "approved":
            return _decision_page("That device was already APPROVED from this email. If you "
                                  "meant to refuse it, revoke it in the Lukas panel -- this "
                                  "link can no longer change it.")
        return _decision_page("This link has expired. Nothing was changed.")
    return _decision_page("Refused. That device cannot be used as %s.<br><br>"
                          "If this was unexpected, consider changing her spoken "
                          "phrase in the panel." % res["name"])


@router.post("/api/person/notes-seen")
async def person_notes_seen(request: Request):
    """Mark that this person has been told about a release. Idempotent."""
    b = await request.json()
    vuid = (b.get("voice_uid") or "").strip()
    ver = (b.get("version") or "").strip()
    if not (vuid and ver):
        return {"ok": False}
    p = registry.person_by_voice_uid(vuid)
    if not p:
        return {"ok": False}
    import sqlite3 as _sq
    con = _sq.connect(os.environ.get("CP_DB_PATH", "/data/cp.db"))
    con.execute("UPDATE person SET notes_seen_version=? WHERE id=?", (ver, p["id"]))
    con.commit()
    con.close()
    return {"ok": True}


@router.get("/api/caregiver/context")
def caregiver_context_voice(voice_uid: str = ""):
    """Everything a caregiver would open the panel to read, in one call.

    Deliberately assembled from the SAME builders the panel and the digest use, so a
    caregiver cannot be told one story by email and another by voice."""
    cg = registry.person_by_voice_uid(voice_uid) if voice_uid else None
    if not cg or not cg.get("is_caregiver"):
        return {"known": False}
    fams = registry.families_of_caregiver(cg.get("google_email") or "") or [cg["family_id"]]
    mail = registry.inbox_for_email(cg.get("google_email") or "")
    unread = [m for m in mail if not m.get("read_at")]
    out = {"known": True, "name": cg["name"], "families": fams,
           "unread": [{"id": m.get("id"), "from": m.get("from_name"), "text": m.get("body"),
                       "when": (m.get("created_at") or "")[:16]} for m in unread[:10]],
           "recipients": []}
    for fam in fams:
        d = registry.family_detail(fam) or {"persons": []}
        for p in d.get("persons") or []:
            if not p.get("is_care_recipient"):
                continue
            vu = p.get("voice_uid")
            sess = registry.sessions_for(vu, 5) if vu else []
            notes = memory.status_notes(vu) if vu else {"latest_summary": "", "notable": []}
            out["recipients"].append({
                "id": p["id"], "name": p["name"], "family_id": fam,
                "last_call": (sess[0]["started"][:16] if sess else ""),
                "calls_listed": len(sess),
                "recent": notes.get("latest_summary") or "",
                "notable": notes.get("notable") or []})
    return out


@router.post("/api/caregiver/announce")
async def caregiver_announce_voice(request: Request):
    """Leave a message to be spoken to her at her next call, attributed to him."""
    b = await request.json()
    cg = registry.person_by_voice_uid((b.get("voice_uid") or "").strip())
    text = (b.get("text") or "").strip()
    to_name = (b.get("to") or "").strip().lower()
    if not cg or not text:
        return {"queued": False}
    fams = registry.families_of_caregiver(cg.get("google_email") or "") or [cg["family_id"]]
    targets = []
    for fam in fams:
        d = registry.family_detail(fam) or {"persons": []}
        targets += [p for p in (d.get("persons") or []) if p.get("is_care_recipient")]
    if to_name:
        # Inflection-robust. A caregiver names the person in whatever case the sentence
        # puts them in, and a substring match fails on inflecting languages: in Russian
        # the genitive of a name does not contain the nominative, so the ward was
        # reported as absent and the caregiver was told she was not in his care. Score
        # by name shape with an ambiguity guard instead.
        _who, _st = registry.resolve_recipient_by_name(targets, to_name)
        if _st == "ambiguous":
            return {"queued": False, "ambiguous": [p["name"] for p in targets]}
        if not _who:
            return {"queued": False, "reason": "no one by that name"}
        targets = [_who]
    if not targets:
        return {"queued": False, "reason": "nobody is being cared for here"}
    if len(targets) > 1:
        # Never guess who a message is for. Two people, two different lives, and the
        # message is spoken aloud to whoever gets it.
        return {"queued": False, "ambiguous": [p["name"] for p in targets]}
    done = []
    for p in targets[:1]:
        if p.get("voice_uid"):
            mid = registry.post_message(p.get("family_id") or cg["family_id"], cg["id"],
                                        p["id"], text)
            memory.enqueue_announce(p["voice_uid"], text, source=cg["name"] or registry.GONE_LABEL,
                                    category="caregiver", message_id=mid)
            done.append(p["name"])
    registry.log_event("person:%s" % cg["voice_uid"], "caregiver_announce_voice", "",
                       {"to": done, "chars": len(text)})
    return {"queued": bool(done), "to": done}


@router.get("/api/person/messages")
def person_messages(voice_uid: str = "", unread: int = 0, limit: int = 20):
    """One person's mailbox, by voice identity. Serves the care recipient side.

    This is what check_messages should have been reading all along. It used to query
    the agent's own internal bus -- a channel nothing in this product ever writes to
    -- so "есть новости?" was answered from a mailbox that was structurally empty and
    always would be. The companion then had nothing to relay and said so, which read
    as a message that had gone nowhere."""
    p = registry.person_by_voice_uid(voice_uid) if voice_uid else None
    if not p:
        return {"known": False, "messages": []}
    # Oldest first: what her family said first is what she should hear first, and the
    # page is now smaller than the backlog can be.
    rows = registry.inbox_for_person(p["id"], limit, unread_only=bool(unread), oldest_first=True)
    total = registry.unread_count_for_person(p["id"])
    return {"known": True, "name": p["name"], "unread_total": total,
            "remaining": max(0, total - len(rows)),
            "messages": [
                {"id": m["id"], "from": m.get("from_name") or "", "text": m["body"],
                 "when": (m.get("created_at") or "")[:16], "read": bool(m.get("read_at"))}
                for m in rows]}


@router.post("/api/person/messages/{message_id}/read")
async def person_message_read(message_id: int, request: Request):
    """Mark it heard. Said out loud to her IS delivery -- there is no screen where she
    could see it again, so the moment Lukas reads it is the only moment it arrives."""
    b = await request.json()
    p = registry.person_by_voice_uid((b.get("voice_uid") or "").strip())
    if not p:
        return {"ok": False}
    return {"ok": registry.mark_message_read(message_id, p["id"])}


@router.post("/api/alerts/break-glass")
async def break_glass(request: Request):
    """The voice fork posts here when a caller says a distress phrase. We email
    the recipient's family caregivers urgently with the cited utterance + time.
    No auth (internal network trust, like record-voice). No diagnostic language."""
    b = await request.json()
    vuid = (b.get("voice_uid") or b.get("identity") or "").strip()
    text = (b.get("text") or "").strip()
    rec = registry.recipient_by_voice_uid(vuid) if vuid else None
    if not rec:
        return {"alerted": 0}
    from datetime import datetime, timezone
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    subject = f"[Lukas] Please check on {rec['name']} now"
    body = ("This is an urgent, automated note from Lukas.\n\n"
            f"During a call just now, {rec['name']} said something that may need an immediate "
            f"check:\n  \"{text}\"\n\nTime: {when} UTC\n\n"
            f"Please reach out to {rec['name']} right away, or call emergency services if "
            f"appropriate. Lukas has also asked {rec['name']} to call emergency services or get "
            "someone nearby.\n")
    sent = [e for e in registry.digest_recipients(rec["family_id"]) if _send_email(e, subject, body)]
    # The emergency utterance is the most sensitive thing she ever says, and the alert
    # email already carries it to the people who need it. What belongs in the permanent
    # record is that an alert fired, when, and who was told.
    registry.log_event(f"recipient:{vuid}", "break_glass", (b.get("session_id") or ""),
                       {"chars": len(text), "alerted": sent})
    return {"alerted": len(sent), "recipient": rec["name"]}


# --- panel (Tailwind) ---------------------------------------------------------

@router.get("/admin", response_class=HTMLResponse)
@router.get("/admin/", response_class=HTMLResponse)
def panel(request: Request):
    email = _get_email(request)
    if not email:
        return HTMLResponse(_LOGIN_HTML)
    return HTMLResponse(_PANEL_HTML.replace("__EMAIL__", email))


_LOGIN_HTML = """<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Lukas care</title>
<script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-stone-100 text-stone-800 antialiased flex items-center justify-center p-4">
<div class="max-w-sm w-full bg-white rounded-2xl border border-stone-200 shadow-sm p-6 sm:p-8 text-center space-y-5">
<h1 class="text-2xl font-semibold tracking-tight">Lukas care</h1>
<p class="text-stone-600 text-sm leading-relaxed">Sign in to look after your family member.</p>
<a href="/admin/auth/google" class="block w-full px-5 py-3 rounded-lg bg-[#E9573F] text-white font-medium hover:bg-[#d84a34] active:bg-[#c44230] transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-[#E9573F]">Sign in with Google</a>
</div></body></html>"""

_PANEL_HTML = """<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Lukas care</title>
<script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-stone-100 text-stone-800 antialiased">
<header class="border-b border-stone-200 bg-white/90 backdrop-blur sticky top-0 z-10">
<div class="max-w-3xl mx-auto px-4 py-3 flex items-center justify-between gap-3">
<h1 class="text-lg font-semibold tracking-tight">Lukas care</h1>
<div class="text-sm text-stone-500 flex items-center gap-3 min-w-0">
<span id=who class="truncate max-w-[45vw] sm:max-w-none">__EMAIL__</span>
<button id=logout class="text-stone-600 hover:text-stone-900 underline shrink-0">Log out</button>
</div></div></header>
<main class="max-w-3xl mx-auto px-4 py-6 space-y-5" id=app></main>
<script>
const E=(t,c,h)=>{const e=document.createElement(t);if(c)e.className=c;if(h!=null)e.innerHTML=h;return e};
const api=(u,m,b)=>fetch(u,{method:m||'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined}).then(r=>r.json().then(j=>({ok:r.ok,j})));
const esc=s=>(s==null?'':String(s)).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
document.getElementById('logout').onclick=()=>fetch('/admin/logout',{method:'POST'}).then(()=>location.href='/admin');
const app=document.getElementById('app');
// Who is signed in, kept where every view can reach it. openFamily() needs it to find
// the caregiver's own row among the family's people.
let ME={};
const card=cls=>E('div','bg-white rounded-2xl border border-stone-200 shadow-sm p-4 sm:p-5 '+(cls||''));
// Targets are 40px tall so they can be hit with a thumb; every button has a hover
// and a visible keyboard focus ring, which none of them had.
const BTN_BASE='px-4 py-2 rounded-lg text-sm font-medium whitespace-nowrap shrink-0 transition-colors hover:opacity-90 active:opacity-80 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-stone-400 disabled:opacity-50 disabled:pointer-events-none';
const btn=(label,cls)=>{const b=E('button',BTN_BASE+' '+(cls||''));b.textContent=label;return b};
const FIELD_BASE='w-full min-w-0 border border-stone-300 rounded-lg px-3 py-2 text-sm placeholder:text-stone-400 focus:outline-none focus:border-stone-500 focus:ring-2 focus:ring-stone-200';
const field=(ph,type)=>{const i=E('input',FIELD_BASE);i.placeholder=ph;if(type)i.type=type;return i};

// A confirmation that looks like part of this product rather than a browser error.
// Resolves true only on the destructive button; Esc, the backdrop and Cancel all
// resolve false, so the dangerous answer is the one that takes a deliberate click.
// `typeToConfirm` demands the person's name back before the button will work -- used
// for the one action that cannot be undone.
const ask=(title,body,confirmLabel,typeToConfirm)=>new Promise(resolve=>{
  const dlg=E('dialog','rounded-2xl border border-stone-200 p-0 shadow-xl w-[min(28rem,92vw)] backdrop:bg-stone-900/40');
  const wrap=E('div','p-5');
  wrap.append(E('h3','font-semibold text-base mb-1',esc(title)));
  wrap.append(E('p','text-sm text-stone-600',esc(body)));
  let typed=null;
  if(typeToConfirm){
    wrap.append(E('p','text-sm text-stone-600 mt-3','Type <b>'+esc(typeToConfirm)+'</b> to confirm.'));
    typed=field(typeToConfirm);typed.className+=' mt-1';wrap.append(typed);
  }
  const row=E('div','mt-5 flex flex-col-reverse sm:flex-row sm:justify-end gap-2');
  const cancel=btn('Cancel','bg-stone-100 hover:bg-stone-200 w-full sm:w-auto');
  const go=btn(confirmLabel,'bg-[#E9573F] text-white w-full sm:w-auto');
  const sync=()=>{go.disabled=!!typeToConfirm&&typed.value.trim()!==typeToConfirm;};
  if(typed){typed.oninput=sync;}
  sync();
  let done=false;
  const finish=v=>{if(done)return;done=true;resolve(v);try{dlg.close();}catch(e){}dlg.remove();};
  cancel.onclick=()=>finish(false);
  go.onclick=()=>finish(true);
  dlg.addEventListener('cancel',e=>{e.preventDefault();finish(false);});   // Esc
  dlg.addEventListener('click',e=>{if(e.target===dlg)finish(false);});     // backdrop
  row.append(cancel,go);wrap.append(row);dlg.append(wrap);
  document.body.append(dlg);dlg.showModal();
  (typed||cancel).focus();
});

// An error belongs where the thing that failed is, not in a modal over the whole page.
const inlineErr=(host,msg)=>{
  const old=host.querySelector('[data-err]');if(old)old.remove();
  const e=E('div','text-xs text-[#E9573F] mt-1',esc(msg));e.dataset.err='1';host.append(e);
  return e;
};
const m0=v=>v||'someone';
async function load(){
  app.innerHTML='';
  const me=(await api('/admin/api/me')).j;ME=me;
  document.getElementById('who').textContent=me.email;
  // Messages. Two halves of one thing now: what arrived and what you sent. The Sent
  // half did not exist -- the panel could only ever show one direction of a
  // conversation that has always had two.
  const ib=card();const ibh=E('div','flex flex-wrap items-center justify-between gap-2 mb-2');
  ibh.append(E('h2','font-semibold','Messages'));const ibc=E('span','text-xs text-white bg-[#E9573F] rounded-full px-2 py-0.5 hidden');ibh.append(ibc);
  const tabs=E('div','flex gap-1 ml-auto');
  const TAB_ON='px-3 py-1 rounded-lg text-xs font-medium bg-stone-800 text-white';
  const TAB_OFF='px-3 py-1 rounded-lg text-xs font-medium bg-stone-100 text-stone-600 hover:bg-stone-200';
  const tIn=E('button',TAB_ON);tIn.textContent='Received';
  const tOut=E('button',TAB_OFF);tOut.textContent='Sent';
  tabs.append(tIn,tOut);ibh.append(tabs);
  ib.append(ibh);const ibl=E('div','space-y-1');ib.append(ibl);app.append(ib);
  const drawMsgs=(ms,box)=>{ibl.textContent='';
    if(!ms.length){ibl.append(E('div','text-sm text-stone-400',box==='in'?'Nothing has arrived yet.':'You have not sent anything yet.'));return;}
    ms.forEach(m=>{const unread=box==='in'&&!m.read_at;
      const row=E('div','text-sm border rounded px-2 py-1 '+(unread?'bg-amber-50':''));
      row.append(E('div',null,'<b>'+esc(box==='in'?m.from_name:('\u2192 '+(m.to_name||'')))+':</b> '+esc(m.body)));
      const when=(m.created_at||'').slice(0,16).replace('T',' ');
      row.append(E('div','text-xs text-stone-400',when+(unread?' \u00b7 new':(box==='out'&&m.read_at?' \u00b7 read':''))));
      if(unread)row.onclick=()=>{fetch('/admin/api/inbox/'+m.id+'/read',{method:'POST'}).then(()=>load());};
      ibl.append(row);});};
  api('/admin/api/inbox').then(r=>{
    if(r.j.unread){ibc.textContent=r.j.unread+' new';ibc.classList.remove('hidden');}
    drawMsgs(r.j.messages||[],'in');});
  tIn.onclick=()=>{tIn.className=TAB_ON;tOut.className=TAB_OFF;
    api('/admin/api/inbox').then(r=>drawMsgs(r.j.messages||[],'in'));};
  tOut.onclick=()=>{tOut.className=TAB_ON;tIn.className=TAB_OFF;
    api('/admin/api/outbox').then(r=>drawMsgs(r.j.messages||[],'out'));};
  const cf=card();cf.append(E('h2','font-semibold mb-3','Your families'));
  const list=E('div','space-y-2');cf.append(list);
  if(!me.families||!me.families.length)list.append(E('p','text-stone-500 text-sm','No families yet. Create one below.'));
  (me.families||[]).forEach(f=>{const row=E('div','flex flex-wrap items-center justify-between gap-2 border rounded-lg px-3 py-2');
    row.append(E('span','font-medium',esc(f.name)));
    const open=btn('Manage','bg-stone-100 hover:bg-stone-200');open.onclick=()=>openFamily(f.family_id);row.append(open);list.append(row);});
  const nf=E('div','mt-4 flex flex-col sm:flex-row gap-2 sm:items-center');const nn=field('New family name, e.g. Ivanov');const nb=btn('Create family','bg-[#E9573F] text-white w-full sm:w-auto');
  nb.onclick=async()=>{if(!nn.value.trim())return;await api('/admin/api/families','POST',{name:nn.value.trim()});load();};
  nf.append(nn,nb);cf.append(nf);app.append(cf);
}
async function openFamily(fid){
  app.innerHTML='';const back=btn('Back','text-stone-600 underline px-0 hover:text-stone-900');back.onclick=load;app.append(back);
  const d=(await api('/admin/api/families/'+fid)).j;
  const head=card();head.append(E('h2','font-semibold text-lg',esc(d.family.name)));
  // Talk to Lukas as yourself, from here. The panel session already proves who you are,
  // so there is nothing to copy: this enrolls THIS browser as your own device and opens
  // the same client the family uses. The server reads the role off the device and gives
  // you the caregiver mode -- ask after the people you look after, leave them a message.
  // Your own name in this family. It is what the people you look after hear when
  // Lukas passes on a message from you, so an unset one is worth pointing at.
  const meRow=E('div','mt-3 flex flex-col sm:flex-row gap-2 sm:items-center');
  const meName=(d.persons||[]).filter(p=>p.is_caregiver&&(p.google_email||'').toLowerCase()===(ME.email||'').toLowerCase())[0]||{};
  const mi=field('Your name, as she hears it');mi.value=meName.name||'';
  const mbtn=btn('Save','bg-stone-100 hover:bg-stone-200 w-full sm:w-auto');
  const meWrap=E('div','mt-3');
  mbtn.onclick=async()=>{if(!mi.value.trim())return;
    const r=await api('/admin/api/families/'+fid+'/me','POST',{name:mi.value.trim()});
    if(!r.ok){inlineErr(meWrap,'Could not save: '+(r.j.error||'unknown error'));return;}
    openFamily(fid);};
  meRow.append(E('span','text-xs text-stone-500 shrink-0','You:'),mi,mbtn);
  meWrap.append(meRow);
  // The exact words she hears, so this is not a promise the backend has to keep in
  // its own wording -- it was already out of step with it once.
  if(!(meName.name||'').trim())meWrap.append(E('div','text-xs text-amber-700 mt-1','not set \u2014 she will hear \u201csomeone in the family\u201d'));
  head.append(meWrap);
  const tvr=E('div','mt-3 flex flex-col sm:flex-row gap-2 sm:items-center');
  const tvb=btn('Talk to Lukas','bg-stone-800 text-white w-full sm:w-auto');
  tvb.onclick=async()=>{
    const was=tvb.textContent;tvb.disabled=true;tvb.textContent='Opening\u2026';
    const r=await api('/admin/api/families/'+fid+'/voice-link','POST',{});
    if(!r.ok){inlineErr(tvr,r.j.error==='cap reached'
      ?'You already have the maximum number of devices set up. Remove one first.'
      :('Could not open the voice mode: '+(r.j.error||'unknown error')));
      tvb.disabled=false;tvb.textContent=was;return;}
    location.href=r.j.url;};
  tvr.append(tvb);
  tvr.append(E('span','text-xs text-stone-500','opens the companion as you, on this device'));
  head.append(tvr);app.append(head);
  const recips=(d.persons||[]).filter(p=>p.is_care_recipient);
  const rc=card();rc.append(E('h3','font-semibold mb-3','Care recipients'));
  if(!recips.length)rc.append(E('p','text-stone-500 text-sm','None yet.'));
  recips.forEach(p=>{const box=E('div','border rounded-lg p-3 mb-2');
    box.append(E('div','font-medium',esc(p.name)+' <span class=\"text-stone-400 text-xs\">'+esc(p.relation||'')+'</span>'));
    box.append(E('div','text-xs text-stone-500','lang '+esc(p.language||'-')));
    const stt=E('div','mt-1 text-sm');box.append(stt);
    api('/admin/api/recipients/'+p.id+'/status').then(r=>{const s=r.j;
      const bits=[s.last_call?('last call '+(s.last_call.when||'').slice(0,16).replace('T',' ')):'no calls yet', (s.calls_7d||0)+' in 7d'];
      stt.innerHTML='<span class=\"text-stone-500\">'+bits.join(' \\u00b7 ')+'</span>';
      if(s.latest_summary)stt.append(E('div','text-stone-700 mt-0.5',esc(s.latest_summary)));
      if(s.notable&&s.notable.length)stt.append(E('div','text-amber-700 mt-0.5','Worth a look: '+esc(s.notable.join('; '))));});
    const cns=E('div','mt-1 text-xs');
    if(p.consent_disclosed){cns.className='mt-1 text-xs text-emerald-700';cns.textContent='Consent recorded '+((p.consent_at||'').slice(0,10))+(p.consent_text?' \u2014 \u201c'+p.consent_text+'\u201d':'');}
    else{cns.className='mt-1 text-xs text-stone-400';cns.textContent='Consent not recorded yet';}
    box.append(cns);
    const pv=E('div','mt-2 flex flex-col sm:flex-row gap-2 sm:items-center text-xs');pv.append(E('span','text-stone-500 shrink-0','Voice/model:'));
    const vsel=E('select','border rounded px-2 py-1.5 text-xs min-w-0 w-full sm:w-auto');const msel=E('select','border rounded px-2 py-1.5 text-xs min-w-0 w-full sm:w-auto');
    api('/admin/api/choices').then(r=>{(r.j.voices||[]).forEach(v=>{const o=E('option');o.value=v;o.textContent=v;if(p.voice_pref===v)o.selected=true;vsel.append(o);});
      const vd=E('option');vd.value='';vd.textContent='(default voice)';if(!p.voice_pref)vd.selected=true;vsel.insertBefore(vd,vsel.firstChild);
      (r.j.models||[]).forEach(m=>{const o=E('option');o.value=m[0];o.textContent=m[1];if(p.model_pref===m[0])o.selected=true;msel.append(o);});
      const md=E('option');md.value='';md.textContent='(default model)';if(!p.model_pref)md.selected=true;msel.insertBefore(md,msel.firstChild);});
    const savep=async()=>{await api('/admin/api/recipients/'+p.id+'/prefs','POST',{voice:vsel.value||null,model:msel.value||null});};
    vsel.onchange=savep;msel.onchange=savep;pv.append(vsel,msel);box.append(pv);
    const del=btn('Delete all data','text-red-600 underline px-0 mt-1');
    del.onclick=async()=>{
      // Type-to-confirm, because as of today this really is irreversible. It used to
      // unlink the memory document and leave the transcripts and messages behind, so
      // the warning promised more than the button did; now it removes all three.
      if(await ask('Delete everything Lukas holds about '+p.name+'?',
                   'Her conversations, everything Lukas learned about her, and every message she sent or was sent. This cannot be undone. Anything already emailed to the family cannot be taken back.',
                   'Delete it all', p.name)){
        await fetch('/admin/api/recipients/'+p.id+'/data',{method:'DELETE'});openFamily(fid);}};
    box.append(del);
    // Devices, and the link that creates one. A device exists because somebody here
    // deliberately made it exist -- there is no other way in, so this is the only place
    // access is granted, and the only place it is taken away.
    const devs=E('div','mt-2 space-y-1');box.append(devs);
    const drawDevices=()=>{devs.textContent='';
      api('/admin/api/persons/'+p.id+'/devices').then(r=>{
        const ds=(r.j.devices||[]).filter(d=>d.status==='trusted');
        ds.forEach(dv=>{const dr=E('div','flex flex-wrap items-center justify-between gap-2 text-sm');
          const by=dv.enrolled_by?(' · set up by '+dv.enrolled_by):'';
          dr.append(E('span','text-emerald-700 min-w-0 break-words',esc((dv.label||'device')+by+' · last call '+((dv.last_seen||'').slice(0,10)||'never'))));
          const rb=btn('Remove','text-red-600 underline px-0');
          rb.onclick=async()=>{
            if(await ask('Remove '+(dv.label||'this device')+'?',
                         p.name+' will not be able to call from it until you send a new setup link.',
                         'Remove it')){
              await api('/admin/api/devices/'+dv.id+'/revoke','POST');drawDevices();}};
          dr.append(rb);devs.append(dr);});
        if(!ds.length)devs.append(E('div','text-xs text-stone-400','no devices yet — send a setup link below and open it on her phone'));
        (r.j.outstanding_links||[]).forEach(t=>{
          devs.append(E('div','text-xs text-amber-700',esc('setup link waiting to be used · expires '+(t.expires_at||'').slice(0,16).replace('T',' '))));});
        const cap=r.j.cap||0, used=ds.length+((r.j.outstanding_links||[]).length);
        const row=E('div','mt-2 flex flex-col sm:flex-row gap-2 sm:items-center');
        const ttl=E('select','border rounded px-2 py-1.5 text-sm min-w-0 w-full sm:w-auto');
        [[24,'24 hours'],[72,'3 days'],[168,'7 days']].forEach(o=>{const e=E('option');e.value=o[0];e.textContent=o[1];if(o[0]===72)e.selected=true;ttl.append(e);});
        const mk=btn('Setup link','bg-stone-800 text-white w-full sm:w-auto');
        mk.onclick=async()=>{
          const res=await api('/admin/api/persons/'+p.id+'/enroll-link','POST',{ttl_hours:parseInt(ttl.value,10)});
          if(!res.ok){inlineErr(row,res.j.error==='cap reached'
            ?('There are already '+cap+' devices or links for '+p.name+'. Remove one first.')
            :('Could not create a link: '+(res.j.error||'unknown error')));return;}
          // Shown once, here, for the caregiver to copy. This service never sends it:
          // a link we transmit is a working credential sitting in a mailbox for as long
          // as it lives, and whoever needs to pass it on can choose how.
          const w=E('div','mt-2 p-2 border rounded bg-stone-50 text-sm');
          w.append(E('div','font-semibold mb-1','Open this on '+esc(p.name)+"'s phone, once:"));
          const lr=E('div','flex flex-col sm:flex-row gap-2 sm:items-center');
          const inp=document.createElement('input');
          inp.className='flex-1 border rounded px-1 py-1 text-xs';inp.value=res.j.url;inp.readOnly=true;
          inp.onclick=()=>inp.select();
          const cp=btn('Copy','bg-stone-800 text-white w-full sm:w-auto');
          cp.onclick=async()=>{
            // The modern API needs a secure context; select-and-execCommand is the
            // fallback for an operator running this over plain http on a LAN.
            try{ await navigator.clipboard.writeText(inp.value); }
            catch(e){ inp.select(); try{ document.execCommand('copy'); }catch(e2){} }
            const was=cp.textContent; cp.textContent='Copied';
            setTimeout(()=>{cp.textContent=was;},1500);
          };
          lr.append(inp,cp);
          w.append(lr);
          w.append(E('div','text-xs text-stone-500 mt-1','It works once and stops working '+esc((res.j.expires_at||'').slice(0,16).replace('T',' '))+'. It is shown only now — copy it before you leave this page.'));
          // Deliberately no redraw here: redrawing would wipe the one copy of the link.
          devs.append(w);};
        row.append(ttl,mk);
        if(used>=cap){row.textContent='';row.append(E('div','text-xs text-stone-500','Both device slots are in use. Remove one to add another.'));}
        devs.append(row);});};
    drawDevices();
    const sess=E('div','mt-3');sess.append(E('div','text-xs font-semibold text-stone-600 mb-1','Recent calls'));
    const sl=E('div','space-y-1');sess.append(sl);box.append(sess);
    api('/admin/api/recipients/'+p.id+'/sessions').then(r=>{const ss=(r.j.sessions||[]);
      if(!ss.length){sl.append(E('div','text-xs text-stone-400','no calls yet'));return;}
      ss.forEach(s=>{const dur=Math.max(0,Math.round((new Date(s.ended)-new Date(s.started))/1000));
        const row=E('div','text-sm border rounded px-2 py-1');
        const head=E('div','flex flex-wrap items-center justify-between gap-2 cursor-pointer');
        head.append(E('span',null,esc((s.started||'').slice(0,16).replace('T',' '))+' <span class=\"text-stone-400\">'+dur+'s \\u00b7 '+s.turns+' turns</span>'));
        const tr=E('div','mt-1 hidden text-xs text-stone-600 space-y-0.5');
        head.onclick=()=>{if(tr.dataset.loaded){tr.classList.toggle('hidden');return;}
          api('/admin/api/sessions/'+s.session_id+'/turns').then(t=>{(t.j.turns||[]).forEach(x=>tr.append(E('div',null,'<b>'+(x.role==='user'?esc(p.name):'Lukas')+':</b> '+esc(x.text))));tr.dataset.loaded='1';tr.classList.remove('hidden');});};
        row.append(head,tr);sl.append(row);});});
    // Her mailbox. The Sent half is the point: she is the person least able to
    // remember that she asked for something to be passed on, and until now nothing
    // anywhere could show that she had.
    const mb=E('div','mt-3');mb.append(E('div','text-xs font-semibold text-stone-600 mb-1','Her messages'));
    const mbl=E('div','space-y-1 mb-2');mb.append(mbl);
    api('/admin/api/recipients/'+p.id+'/messages').then(r=>{
      const rows=[].concat((r.j.inbox||[]).map(m=>({m:m,dir:'in'})),
                           (r.j.outbox||[]).map(m=>({m:m,dir:'out'})))
                   .sort((a,b)=>(b.m.created_at||'').localeCompare(a.m.created_at||'')).slice(0,8);
      if(!rows.length){mbl.append(E('div','text-xs text-stone-400','Nothing sent or received yet.'));return;}
      rows.forEach(x=>{const m=x.dir==='in'
          ? '\u2190 from '+esc(m0(x.m.from_name))+': '+esc(x.m.body)
          : '\u2192 to '+esc(m0(x.m.to_name))+': '+esc(x.m.body);
        const line=E('div','text-xs '+(x.dir==='in'?'text-stone-700':'text-stone-500'),m);
        line.title=(x.m.created_at||'').slice(0,16).replace('T',' ')+(x.m.read_at?' \u00b7 read':'');
        mbl.append(line);});});
    box.append(mb);
    const anc=E('div','mt-3');anc.append(E('div','text-xs font-semibold text-stone-600 mb-1','Message for next call'));
    const al=E('div','space-y-1 mb-1');anc.append(al);
    api('/admin/api/recipients/'+p.id+'/announces').then(r=>{(r.j.pending||[]).forEach(m=>{al.append(E('div','text-xs text-amber-700','\u23f3 '+esc(m.text)));});});
    const ar=E('div','flex flex-col sm:flex-row gap-2 sm:items-center');const ai=field('e.g. take your blood pressure pill at 6');const ab=btn('Queue','bg-stone-800 text-white w-full sm:w-auto');
    ab.onclick=async()=>{if(!ai.value.trim())return;await api('/admin/api/recipients/'+p.id+'/announce','POST',{text:ai.value.trim()});ai.value='';openFamily(fid);};
    ar.append(ai,ab);anc.append(ar);box.append(anc);
    rc.append(box);});
  const af=E('div','mt-4 grid grid-cols-1 sm:grid-cols-2 gap-2');
  // No password field: she is never asked for anything. Adding her creates the person;
  // giving her a way in is the separate, deliberate act of sending a setup link.
  const an=field('Name');const ar=field('Relation, e.g. grandmother');const al=field('Language, e.g. ru');
  const ab=btn('Add recipient','bg-[#E9573F] text-white col-span-1 sm:col-span-2 w-full');
  ab.onclick=async()=>{if(!an.value.trim())return;await api('/admin/api/families/'+fid+'/recipients','POST',{name:an.value.trim(),relation:ar.value,language:al.value});openFamily(fid);};
  af.append(an,ar,al,ab);rc.append(af);app.append(rc);
  const ic=card();ic.append(E('h3','font-semibold mb-3','Invite a caregiver'));
  const ir=E('div','flex flex-col sm:flex-row gap-2 sm:items-center');const ie=field('email','email');const ib=btn('Send invite','bg-stone-800 text-white w-full sm:w-auto');
  const im=E('div','text-sm text-stone-500 mt-2');
  ib.onclick=async()=>{if(!ie.value.trim())return;const r=await api('/admin/api/families/'+fid+'/invite','POST',{email:ie.value.trim()});im.textContent=r.j.email_sent?('Invite emailed to '+ie.value):('Invite link: '+r.j.link);};
  ir.append(ie,ib);ic.append(ir,im);app.append(ic);
  const dc=card();dc.append(E('h3','font-semibold mb-2','Daily digest'));
  const dprev=E('pre','text-xs bg-stone-50 border rounded p-2 whitespace-pre-wrap text-stone-700','loading...');
  api('/admin/api/families/'+fid+'/digest').then(r=>dprev.textContent=r.j.digest||'(empty)');
  const db=btn('Send digest now','bg-stone-800 text-white w-full sm:w-auto');const dm=E('span','text-sm text-stone-500 sm:ml-2');
  db.onclick=async()=>{const r=await api('/admin/api/families/'+fid+'/digest/send','POST');dm.textContent='Sent to '+(r.j.count||0)+' caregiver(s)';};
  const dh=E('div','mt-2 flex flex-col sm:flex-row gap-2 sm:items-center');dh.append(db,dm);dc.append(dprev,dh);app.append(dc);
}
load();
</script></body></html>"""
