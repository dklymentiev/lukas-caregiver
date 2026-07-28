# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors
"""Camera turns: bounded here, on the server, and never persisted anywhere.

WHY THIS IS A MODULE AND NOT A FEW LINES IN THE HANDLER: the rules below are the
feature. A frame is a picture of her flat: her documents, her medicines, the faces of
people visiting her. Everything that decides when a frame is allowed and how many of
them there may be lives in one small file that a reviewer can read in a minute.

WHY THE LIMITS ARE ENFORCED HERE AND NOT IN THE PAGE: the page is code we hand to a
browser. A client that sends frames nobody asked for, or keeps sending them, must be
refused by the service, not trusted to behave.

What is deliberately absent from this file: any path that writes a frame to disk. The
bytes are forwarded into the live session and dropped. There is no cache, no debug
dump, no "just for now" temporary file, and the criteria suite scans the stores to
prove it stayed that way.
"""
import time

# One request means one picture. The burst of three predated the pause that lets her
# aim; with the pause, the extra frames mostly repeat the first one, and a look that
# fails is retried by asking again, which costs one more frame rather than three.
FRAMES_PER_REQUEST = 1

# A ceiling for the whole call, so a stuck or hostile client cannot spend the budget
# and cannot keep the camera producing frames in her flat. Twenty looks: the first
# real reading session used nine in two minutes, and being cut off mid-label is the
# one failure this feature cannot afford.
MAX_FRAMES_PER_SESSION = 25  # twenty-five looks in one call is generous

# A frame at long edge 1024 and quality 0.6 lands around 100 KB. Anything far above
# that is not a photo of a price tag; it is a client doing something else.
MAX_FRAME_BYTES = 250_000

# A look that never got its frames should not hold the door open forever.
REQUEST_TTL_S = 30


class CameraTurn:
    """Per-connection state. One instance per websocket, never shared."""

    def __init__(self):
        self.open_at = 0.0
        self.in_request = 0
        self.total = 0
        self.refusals = 0

    @property
    def is_open(self):
        return bool(self.open_at) and (time.monotonic() - self.open_at) < REQUEST_TTL_S

    def open(self):
        """The model asked to look. Only the tool call opens this door."""
        self.open_at = time.monotonic()
        self.in_request = 0
        return self.remaining_in_session

    def close(self):
        self.open_at = 0.0
        self.in_request = 0

    @property
    def remaining_in_session(self):
        return max(0, MAX_FRAMES_PER_SESSION - self.total)

    def accept(self, b64_len):
        """Decide about one frame. Returns (ok, reason). The reason is for the log:
        a refusal nobody can explain later is how a limit becomes a mystery."""
        approx_bytes = (b64_len or 0) * 3 // 4
        if not self.is_open:
            self.refusals += 1
            return False, "no camera turn is open"
        if approx_bytes > MAX_FRAME_BYTES:
            self.refusals += 1
            return False, "frame too large (%d bytes)" % approx_bytes
        if self.in_request >= FRAMES_PER_REQUEST:
            self.refusals += 1
            return False, "burst already complete (%d frames)" % FRAMES_PER_REQUEST
        if self.total >= MAX_FRAMES_PER_SESSION:
            self.refusals += 1
            return False, "session frame ceiling reached (%d)" % MAX_FRAMES_PER_SESSION
        self.in_request += 1
        self.total += 1
        return True, ""
