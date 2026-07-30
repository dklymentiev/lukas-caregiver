#!/usr/bin/env python3
"""Every browser-facing route, checked through the public URL.

This exists because of a fault no other test in this repository could see. nginx sent the
whole /api prefix to the control plane, so eight routes belonging to the voice service
answered 404 from the outside -- including both ways a device can obtain its credential.
The suite never noticed: every probe in it talks to a container port directly, so the edge
that actually serves people was the one place nothing looked at. A real user was locked
out of her own phone for a day.

Run it against the deployment, not against a container:

    python3 voice/tests/public_routes_probe.py https://lukas.chat

A 404 on any of these is a failure. The status codes otherwise do not matter: 400 or 403
means the request reached the service that owns the route, which is the whole question.
"""
import json
import sys
import urllib.error
import urllib.request

# (method, path, who owns it). A route that 404s is served by the wrong upstream.
ROUTES = [
    ("POST", "/api/device/migrate", "voice"),
    ("POST", "/api/device/claim", "voice"),
    ("POST", "/api/enroll/redeem", "voice"),
    ("POST", "/api/register", "voice"),
    ("POST", "/api/update-profile", "voice"),
    ("POST", "/api/devices/migrate", "control-plane"),
    ("POST", "/api/voice/resolve-device", "control-plane"),
    ("GET", "/", "voice"),
    ("GET", "/admin", "control-plane"),
]


def status(base, method, path):
    req = urllib.request.Request(base.rstrip("/") + path, method=method)
    # WHY: the default urllib agent is refused at the edge with 403. With it every
    # route "passed" for not being a 404 while nothing reached the application.
    req.add_header("User-Agent", "Mozilla/5.0 (compatible; lukas-route-probe)")
    if method == "POST":
        req.data = json.dumps({}).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        print("  %-28s UNREACHABLE (%s)" % (path, type(e).__name__))
        return -1


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "https://lukas.chat"
    print("public route check against %s" % base)
    # The page itself must answer 200. If it does not, the probe is being blocked or
    # the site is down, and route-by-route results would be meaningless noise.
    canary = status(base, "GET", "/")
    if canary != 200:
        print("  canary GET / returned %s, expected 200" % canary)
        print("")
        print("FAIL: the probe cannot reach the site; results would mean nothing")
        return 2
    failed = []
    for method, path, owner in ROUTES:
        code = status(base, method, path)
        # 403 means the edge refused it before the app saw it; on this list that is a
        # fault, not an answer. 404 means it reached the wrong service.
        bad = code in (403, 404) or code < 0
        print("  %-6s %-28s %-14s %s%s" % (method, path, owner, code, "  <== WRONG UPSTREAM" if bad else ""))
        if bad:
            failed.append(path)
    if failed:
        print("")
        print("FAIL: %d route(s) not served by their owner: %s" % (len(failed), ", ".join(failed)))
        return 1
    print("")
    print("OK: every route reaches the service that owns it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
