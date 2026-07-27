# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Probe which Gemini 3.x flash model id serves generateContent with reasoning
disabled, and returns valid JSON -- to replace the discontinued gemini-2.5-flash
in the extraction call. Honest: we try candidates and print what actually works.
"""
import json, os, urllib.request, urllib.error

KEY = os.environ.get("GOOGLE_API_KEY") or os.environ["GEMINI_API_KEY"]
CANDIDATES = [
    "gemini-3.1-flash",
    "gemini-3.1-flash-preview",
    "gemini-3-flash",
    "gemini-flash-latest",
    "gemini-2.5-flash",  # control: is it really gone?
]
PROMPT = ('Return ONLY JSON: {"fact_type": "acute|chronic|preference", "text": "..."} '
          'for this: "у меня диабет второго типа, живу с ним много лет".')

# reasoning-off variants to try per model (Gemini 3 uses thinkingConfig.thinkingBudget)
CFG_VARIANTS = [
    ("thinkingBudget=0", {"responseMimeType": "application/json",
                          "thinkingConfig": {"thinkingBudget": 0}}),
    ("no-thinking-cfg", {"responseMimeType": "application/json"}),
]


def call(model, gencfg):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}"
    body = {"contents": [{"parts": [{"text": PROMPT}]}], "generationConfig": gencfg}
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            d = json.loads(r.read().decode())
        txt = d["candidates"][0]["content"]["parts"][0]["text"]
        return "OK", txt[:120]
    except urllib.error.HTTPError as e:
        msg = e.read().decode()[:160]
        return f"HTTP {e.code}", msg
    except Exception as e:
        return type(e).__name__, str(e)[:160]


for m in CANDIDATES:
    for label, cfg in CFG_VARIANTS:
        status, detail = call(m, cfg)
        print(f"{m:28s} {label:18s} -> {status} | {detail}")
