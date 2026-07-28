# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Who is allowed to call the control plane, enforced in code rather than in a proxy.

Until now the answer lived in a docstring -- *"internal docker network only, nothing is
exposed via traefik"* -- and in one Traefik rule that routed only `/admin` here. Not a
line of code enforced it. Twenty-seven routes answered anybody who could reach the port,
including reading and erasing a person's memory, forging an emergency alert, and
queueing words to be spoken aloud to an older adult. On this host the boundary happened
to hold; it was one proxy edit from not holding, and every future deployer inherited the
same loaded gun.

Three classes, and every route must be in exactly one:

  PUBLIC   reachable by anyone, deliberately. Health, the OAuth dance, and the two
           links a caregiver clicks in an email -- those carry their own single-use
           token, which IS the authority, so a session would be the wrong question.
           Also the enrollment endpoints, for the same reason: the link is the proof.

  PANEL    a caregiver with a signed session cookie, further narrowed per route to the
           families they actually belong to. That check already lived in each handler
           and stays there; this layer only guarantees nobody skips the front door.

  SERVICE  the voice service talking to its control plane. A shared secret in a header,
           compared in constant time. Not a network assumption -- a credential.

An unclassified route is refused. That is the point of the design: adding a route
without deciding who may call it fails closed and loudly, instead of quietly becoming
the twenty-eighth open endpoint.
"""
import hmac
import os

from starlette.responses import JSONResponse
from starlette.routing import Match

PUBLIC = "public"
PANEL = "panel"
SERVICE = "service"

# The token the voice service presents. No default: a control plane that cannot tell
# its own voice service from a stranger should not start. `ADMIN_SESSION_SECRET` used
# to have a default and that was F4 -- the same mistake in the same file.
SERVICE_TOKEN = os.environ.get("LUKAS_SERVICE_TOKEN", "").strip()
SERVICE_HEADER = "x-lukas-service"

# Exact route templates, as FastAPI registers them. Matching is done against the routing
# table itself rather than against the raw URL, so a path that reaches a handler is the
# path that was classified -- no chance of a regex that agrees with the router about
# `/api/memory/x` and disagrees about `/api/memory/x/`.
ROUTE_CLASS = {
    # --- public ---------------------------------------------------------------
    ("GET", "/health"): PUBLIC,
    ("GET", "/admin"): PUBLIC,
    ("GET", "/admin/"): PUBLIC,
    ("GET", "/admin/ping"): PUBLIC,
    ("GET", "/admin/auth/google"): PUBLIC,
    ("GET", "/admin/auth/google/callback"): PUBLIC,
    ("POST", "/admin/logout"): PUBLIC,
    # The approval links. Their authority is the single-use token in the query string,
    # which is why they are reachable without a session: the caregiver reading the email
    # on her phone at midnight is not signed in, and asking her to be would mean the
    # device waits until she is.
    ("GET", "/admin/device/approve"): PUBLIC,
    ("GET", "/admin/device/refuse"): PUBLIC,
    ("GET", "/device/approve"): PUBLIC,
    ("GET", "/device/refuse"): PUBLIC,
    # The decision itself is a POST from the page those links open. A mail scanner or a
    # prefetch fetching the link changes nothing; only the button does.
    ("POST", "/admin/device/approve"): PUBLIC,
    ("POST", "/admin/device/refuse"): PUBLIC,
    ("POST", "/device/approve"): PUBLIC,
    ("POST", "/device/refuse"): PUBLIC,
    # Enrollment. Same reasoning: the link IS the credential, and the browser opening it
    # has nothing else to present yet -- that is the entire point of enrolling.
    ("POST", "/api/devices/enroll"): PUBLIC,
    ("POST", "/api/devices/migrate"): PUBLIC,

    # --- panel (caregiver session) --------------------------------------------
    ("GET", "/admin/api/me"): PANEL,
    ("GET", "/admin/api/choices"): PANEL,
    ("GET", "/admin/api/inbox"): PANEL,
    ("POST", "/admin/api/inbox/{mail_id}/read"): PANEL,
    ("POST", "/admin/api/families"): PANEL,
    ("GET", "/admin/api/families/{fid}"): PANEL,
    ("POST", "/admin/api/families/{family_id}/invite"): PANEL,
    ("POST", "/admin/api/families/{family_id}/me"): PANEL,
    ("POST", "/admin/api/families/{family_id}/voice-link"): PANEL,
    ("GET", "/admin/api/outbox"): PANEL,
    ("GET", "/admin/api/recipients/{rid}/messages"): PANEL,
    ("GET", "/admin/api/families/{fid}/digest"): PANEL,
    ("POST", "/admin/api/families/{fid}/digest/send"): PANEL,
    ("POST", "/admin/api/families/{fid}/recipients"): PANEL,
    ("GET", "/admin/api/persons/{pid}/devices"): PANEL,
    ("POST", "/admin/api/persons/{pid}/enroll-link"): PANEL,
    ("POST", "/admin/api/persons/{pid}/enroll-links/revoke"): PANEL,
    ("POST", "/admin/api/devices/{device_id}/revoke"): PANEL,
    ("GET", "/admin/api/recipients/{rid}/status"): PANEL,
    ("GET", "/admin/api/recipients/{rid}/sessions"): PANEL,
    ("GET", "/admin/api/recipients/{rid}/announces"): PANEL,
    ("POST", "/admin/api/recipients/{rid}/announce"): PANEL,
    ("POST", "/admin/api/recipients/{rid}/prefs"): PANEL,
    ("DELETE", "/admin/api/recipients/{rid}/data"): PANEL,
    ("GET", "/admin/api/sessions/{sid}/turns"): PANEL,

    # --- service (the voice service) ------------------------------------------
    ("POST", "/api/ops/notify"): SERVICE,   # a service telling its operator something broke
    ("GET", "/api/agents/{slug}"): SERVICE,
    ("GET", "/api/users/resolve-identity"): SERVICE,
    ("POST", "/api/voice/resolve-device"): SERVICE,
    ("POST", "/api/devices/rotate"): SERVICE,
    ("POST", "/api/devices/logout"): SERVICE,
    ("POST", "/api/devices/request-approval"): SERVICE,
    ("POST", "/api/alerts/break-glass"): SERVICE,
    ("POST", "/api/family/message"): SERVICE,
    ("GET", "/api/person/messages"): SERVICE,
    ("POST", "/api/person/messages/{message_id}/read"): SERVICE,
    ("GET", "/api/family/turns"): SERVICE,
    ("GET", "/api/caregiver/context"): SERVICE,
    ("POST", "/api/caregiver/announce"): SERVICE,
    ("POST", "/api/consent"): SERVICE,
    ("POST", "/api/person/notes-seen"): SERVICE,
    ("POST", "/api/messages/send"): SERVICE,
    ("GET", "/api/messages/inbox"): SERVICE,
    ("POST", "/api/messages/{mid}/status"): SERVICE,
    ("POST", "/api/messages/record-voice"): SERVICE,
    ("GET", "/api/events"): SERVICE,
    ("POST", "/api/events"): SERVICE,
    ("POST", "/api/families"): SERVICE,
    ("GET", "/api/families/{family_id}"): SERVICE,
    ("POST", "/api/families/{family_id}/persons"): SERVICE,
    ("POST", "/api/families/{family_id}/invite"): SERVICE,
    ("POST", "/api/onboarding/email"): SERVICE,
    ("POST", "/api/persons/{person_id}/channels"): SERVICE,
    ("POST", "/api/care-links"): SERVICE,
    ("GET", "/api/memory/recall"): SERVICE,
    ("DELETE", "/api/memory/{guid}"): SERVICE,
    ("DELETE", "/api/conversations/{session_id}"): SERVICE,
    ("GET", "/{guid}"): SERVICE,
    ("PUT", "/doc/{guid}"): SERVICE,
}


def classify(method, path_template):
    return ROUTE_CLASS.get((method.upper(), path_template))


def unclassified(routes):
    """Every (method, path) the app serves that nobody has decided about. The suite
    fails on a non-empty answer, so a new route cannot merge without a decision."""
    out = []
    for r in routes:
        path = getattr(r, "path", None)
        for m in sorted(getattr(r, "methods", []) or []):
            if m in ("HEAD", "OPTIONS") or not path:
                continue
            if classify(m, path) is None:
                out.append((m, path))
    return out


def _match(app, scope):
    """Ask the router which route this request would reach, and return its template."""
    for route in app.routes:
        m, _child = route.matches(scope)
        if m == Match.FULL:
            return getattr(route, "path", None)
    return None


def install(app, get_email):
    """Wire the guard onto the app. `get_email` reads the caregiver session cookie."""

    @app.middleware("http")
    async def guard(request, call_next):
        template = _match(app, request.scope)
        klass = classify(request.method, template) if template else None

        if klass is None:
            # Unknown route -> 404 by the router anyway; unknown CLASS on a route that
            # exists is a bug we refuse rather than guess about.
            if template is None:
                return await call_next(request)
            print("[auth] REFUSED unclassified route %s %s" % (request.method, template))
            return JSONResponse({"error": "not available"}, status_code=403)

        if klass == PUBLIC:
            return await call_next(request)

        if klass == PANEL:
            if not get_email(request):
                return JSONResponse({"error": "not authenticated"}, status_code=401)
            return await call_next(request)

        # SERVICE
        presented = request.headers.get(SERVICE_HEADER, "")
        if not (presented and hmac.compare_digest(presented, SERVICE_TOKEN)):
            return JSONResponse({"error": "not available"}, status_code=401)
        return await call_next(request)

    return app
