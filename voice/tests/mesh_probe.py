# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Mesh memory round-trip probe (smoke A5a): PUT a doc, GET it back with retries
(indexing makes a fresh doc GET-able after a short delay)."""
import httpx, json, time, sys
H = {"X-Workspace": "voice-lukas"}
P = {"content": json.dumps({"probe": 1}), "tags": ["type:smoke"], "source": "smoke"}
w = httpx.put("http://mesh-api:8000/doc/doc_a5a0000000000001", json=P, headers=H, timeout=15, verify=False).status_code
r = 0
for i in range(8):
    r = httpx.get("http://mesh-api:8000/doc_a5a0000000000001", headers=H, timeout=8, verify=False).status_code
    if r == 200:
        break
    time.sleep(2)
print("OK" if w == 200 and r == 200 else f"FAIL {w}/{r}")
