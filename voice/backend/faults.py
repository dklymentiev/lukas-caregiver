# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Buffered fault reporting to whoever keeps this running.

Not caregiver-facing: a caregiver cannot act on a websocket close code, and telling her
family that a socket died would be noise dressed as care. The address is configuration
(LUKAS_OPS_EMAIL, read by the control plane); unset means nobody asked to be told.
"""
import asyncio
import os
import time
from collections import defaultdict

SETTLE_S = float(os.environ.get("LUKAS_NOTIFY_SETTLE_S", "60"))
QUIET_S = float(os.environ.get("LUKAS_NOTIFY_QUIET_S", "300"))

_pending = defaultdict(list)   # category -> lines gathered in the open window
_timers = {}                   # category -> the task that will send it
_last_sent = {}                # category -> (when, how many were swallowed since)


async def _flush(category, send):
    """One report per category, after the dust settles."""
    try:
        await asyncio.sleep(SETTLE_S)
    except asyncio.CancelledError:
        return
    lines = _pending.pop(category, [])
    _timers.pop(category, None)
    if not lines:
        return
    now = time.time()
    last, swallowed = _last_sent.get(category, (0.0, 0))
    if now - last < QUIET_S:
        _last_sent[category] = (last, swallowed + len(lines))
        return
    body = "\n".join(lines[:40])
    if len(lines) > 40:
        body += "\n... and %d more in the same minute." % (len(lines) - 40)
    if swallowed:
        body += "\n\n%d earlier occurrences were held back while this was quiet." % swallowed
    _last_sent[category] = (now, 0)
    await send("Lukas: %s" % category, body)


def report(category, detail, send):
    """Record a fault. Cheap, non-blocking, safe to call from anywhere in the call path.

    `send` is an async callable(subject, body) supplied by the caller, so this module
    knows nothing about mail, HTTP or the control plane.
    """
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    _pending[category].append("%s  %s" % (stamp, detail))
    if category not in _timers:
        _timers[category] = asyncio.create_task(_flush(category, send))
