#!/usr/bin/env python3
"""Acceptance criteria DE10, DE12, DE16, DE30, DE35 -- the voice service half.

Runs INSIDE the voice container. It is handed an enrollment URL that the control
plane minted for a throwaway family (see run-enroll-tests.sh), and exercises the real
HTTP and websocket surfaces the browser uses.

The rest of DE1-DE34 are control-plane properties and live in cp/tests/enroll_probe.py.
"""
import asyncio
import json
import os
import re
import sys

import httpx
import websockets

# By container name, not 127.0.0.1: the cookie is only marked Secure for a host that is
# not plainly local, so testing over loopback would assert the attribute away instead of
# checking it.
VOICE = os.environ.get("VOICE_URL", "http://lukas-voice-enroll:8001")
WS = VOICE.replace("http://", "ws://").replace("https://", "wss://") + "/ws"

_fails = []
_ran = set()


def rec(cid, ok, detail=""):
    _ran.add(cid)
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


async def ws_connect(cookie=None, headers=None):
    """Open the socket the way a browser would, and return the first frame the server
    sends (or None if it closed without saying anything)."""
    hdr = dict(headers or {})
    if cookie:
        hdr["Cookie"] = "lukas_device=%s" % cookie
    # The header keyword was renamed between websockets releases and the failure only
    # surfaces on await, so both spellings are tried around the whole exchange.
    last = None
    for kwname in ("extra_headers", "additional_headers"):
        try:
            async with websockets.connect(WS, **{kwname: hdr}) as ws:
                await ws.send(json.dumps({"type": "init", "voice": "Aoede",
                                          "local_time": "2026-07-25 12:00", "timezone": "UTC",
                                          "ua": "probe", "sw": 400, "sh": 800}))
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=15)
                    return json.loads(raw)
                except asyncio.TimeoutError:
                    return {"type": "(no frame)"}
                except websockets.exceptions.ConnectionClosed:
                    return None
        except TypeError as e:
            last = e
            continue
        except Exception as e:
            return {"type": "(error)", "error": "%s: %s" % (type(e).__name__, e)}
    return {"type": "(error)", "error": "%s: %s" % (type(last).__name__, last)}


async def main(enroll_url):
    path = "/" + enroll_url.split("/", 3)[3] if enroll_url.count("/") >= 3 else enroll_url

    # --- DE10: the credential arrives as a cookie the page cannot read --------
    async with httpx.AsyncClient(base_url=VOICE, follow_redirects=False, timeout=15) as c:
        r = await c.get(path)
        raw_cookie = r.headers.get("set-cookie", "")
        cookie = ""
        m = re.search(r"lukas_device=([^;]+)", raw_cookie)
        if m:
            cookie = m.group(1)
        low = raw_cookie.lower()
        attrs_ok = "httponly" in low and "secure" in low and "samesite" in low
        # And the secret must not come back in the body of anything.
        body_clean = bool(cookie) and cookie not in r.text
        rec("DE10", r.status_code in (302, 303) and bool(cookie) and attrs_ok and body_clean,
            "cookie set with HttpOnly+Secure+SameSite and absent from the body (%s)"
            % (raw_cookie.split("=")[0] + ": " + ", ".join(
                a.strip() for a in raw_cookie.split(";")[1:]) if raw_cookie else "no cookie"))

        # A page load rotates it, and the response carries the replacement.
        r2 = await c.get("/", headers={"Cookie": "lukas_device=%s" % cookie})
        m2 = re.search(r"lukas_device=([^;]+)", r2.headers.get("set-cookie", ""))
        rotated = m2.group(1) if m2 else ""
        rec("DE14b", bool(rotated) and rotated != cookie,
            "loading the page rotates the credential (voice side)")

        # Every failure mode of the link renders the same page.
        bad = await c.get("/enroll/definitely-not-a-token")
        spent = await c.get(path)      # the link from above is spent now
        rec("DE7b", bad.status_code == spent.status_code == 400 and bad.text == spent.text,
            "an unknown link and a spent link are byte-identical (%d)" % bad.status_code)

    # --- DE12: no credential, no identity, and no way to acquire one ----------
    first = await ws_connect(cookie=None)
    rec("DE12", bool(first) and first.get("type") == "unenrolled",
        "an unenrolled device is refused and told to ask its family (got %s)"
        % (first or {}).get("type"))

    # It must not be offered a path either -- no phrase prompt, no approval request.
    text = json.dumps(first or {}, ensure_ascii=False).lower()
    rec("DE12b", not any(w in text for w in ("phrase", "пароль", "approve", "подтверд")),
        "and it is not invited to say anything that would let it in")

    # --- DE30: a header cannot be an identity --------------------------------
    hdr_try = await ws_connect(cookie=None, headers={"Remote-User": "admin"})
    hdr_try2 = await ws_connect(cookie=None, headers={"X-Forwarded-User": "admin"})
    rec("DE30", (hdr_try or {}).get("type") == "unenrolled"
        and (hdr_try2 or {}).get("type") == "unenrolled",
        "Remote-User and X-Forwarded-User establish nothing (%s / %s)"
        % ((hdr_try or {}).get("type"), (hdr_try2 or {}).get("type")))

    # --- DE35 / DE16: the enrolled device connects, and reconnects ------------
    # Admitted means the server got as far as telling the client the session is ready --
    # it resolved the credential, loaded the person and opened the upstream model
    # connection. An error, a closed socket or a refusal must not be allowed to read as
    # "well, it wasn't refused".
    def admitted(f):
        return bool(f) and f.get("type") == "status" and f.get("text") == "ready"

    ok1 = await ws_connect(cookie=rotated)
    rec("DE35", admitted(ok1),
        "an enrolled device reaches a ready session with no password and no prompt (%s%s)"
        % ((ok1 or {}).get("type"), " " + (ok1 or {}).get("error", "") if ok1 and ok1.get("error") else ""))

    # DE16 is the rotation trap: a reconnect presents the cookie the client already
    # holds, because a websocket cannot set one. If rotation were driven by the
    # connection rather than by a page load, this is where a dropped call would strand
    # her mid-conversation.
    ok2 = await ws_connect(cookie=rotated)
    ok3 = await ws_connect(cookie=rotated)
    rec("DE16", admitted(ok2) and admitted(ok3),
        "reconnecting twice with the same cookie still works (%s, %s)"
        % ((ok2 or {}).get("type"), (ok3 or {}).get("type")))

    print("\n%d checked, %d failed%s" % (len(_ran), len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: enroll_ws_probe.py <enroll-url>")
        sys.exit(2)
    sys.exit(asyncio.run(main(sys.argv[1])))
