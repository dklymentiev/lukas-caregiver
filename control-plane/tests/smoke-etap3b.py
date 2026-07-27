#!/usr/bin/env python3
"""Etap 3b acceptance probe (task #2754). Runs on hq, hits lukas-cp on
$CP_BASE_URL. Verifies the memory adapter E1-E5 against the LIVE
cp -> agent-memory pipeline. No hardcoding: every retrieval is real FTS over
really-stored facts. Prints a PASS/FAIL table and exits non-zero on any fail.
"""
import json
import sys
import urllib.request
import urllib.error
import urllib.parse
import uuid

import os
BASE = os.environ.get("CP_BASE_URL", "").rstrip("/")
if not BASE:
    raise SystemExit("CP_BASE_URL is required. This harness deliberately has no default: "
                     "its default used to be the production control plane, and a test "
                     "suite that writes to production by accident is how a fixture "
                     "credential became a live one.")
SVC = os.environ.get("LUKAS_SERVICE_TOKEN", "")
TUID = "11111111-2222-3333-4444-555555555555"
GUID = "doc_" + uuid.UUID(TUID).hex[:16]

results = []


def rec(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json", "X-Lukas-Service": SVC})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def put_blob(memory):
    return req("PUT", f"/doc/{GUID}", {"content": json.dumps(memory, ensure_ascii=False),
                                       "tags": ["type:voice-memory"], "source": "voice"})


def get_blob():
    st, j = req("GET", f"/{GUID}")
    if st != 200:
        return st, None
    return st, json.loads(j["content"])


def fact(fid, ftype, cat, text, created="2026-07-19T20:00:00+00:00", extra=None):
    e = {"id": fid, "direction": "remember", "subtype": "learn", "category": cat,
         "text": text, "created": created, "expires": None, "max_shows": None,
         "shown_count": 0, "status": "active", "fact_type": ftype}
    if extra:
        e.update(extra)
    return e


# clean slate
req("DELETE", f"/api/memory/{GUID}")

# ---- E1: Mesh-contract round-trip + unknown 404 ----------------------------
put_blob({"profile": {"name": "Vera", "language": "ru"}, "queue": []})
st, mem = get_blob()
rec("E1a round-trip profile.name", st == 200 and mem and mem["profile"].get("name") == "Vera",
    f"status={st} name={(mem or {}).get('profile',{}).get('name')}")
st_unknown, _ = req("GET", "/doc_deadbeefdeadbeef")
rec("E1b unknown guid -> 404", st_unknown == 404, f"status={st_unknown}")

# ---- E2: typed facts as searchable docs + no-dup on repeat PUT --------------
facts_mem = {"profile": {"name": "Vera", "language": "ru"}, "queue": [
    fact("F-acute", "acute", "health", "Vera плохо спала ночью, болела спина"),
    fact("F-chronic", "chronic", "health", "у Very хронический диабет второго типа"),
    fact("F-pref", "preference", "food", "Vera любит чай с мятой по вечерам"),
]}
put_blob(facts_mem)
put_blob(facts_mem)  # repeat -> must not duplicate


def recall(q, limit=5):
    st, r = req("GET", f"/api/memory/recall?uid={TUID}&q={urllib.parse.quote(q)}&limit={limit}")
    return st, r.get("facts", [])


# probe each typed fact by a token it actually contains (FTS is exact-token, so
# a single "Vera" query would morphology-miss the genitive "Very" in the chronic
# fact -- that is a retrieval property, not a storage question). Each probe proves
# the fact is stored, individually searchable, and carries the right fact_type.
probes = [("спала", "acute", "F-acute"), ("диабет", "chronic", "F-chronic"),
          ("мятой", "preference", "F-pref")]
e2a_ok = True
e2a_detail = []
for tok, ftype, _ in probes:
    st, r = recall(tok, 10)
    hit = [f for f in r if f.get("fact_type") == ftype]
    e2a_detail.append(f"{tok}:{len(hit)}/{ftype}")
    if st != 200 or len(hit) != 1:
        e2a_ok = False
rec("E2a three typed facts stored+typed", e2a_ok, " ".join(e2a_detail))
# no-dup: after the double PUT, each token still returns exactly one row
st, r = recall("спала", 10)
rec("E2b no duplicates on repeat PUT", len(r) == 1, f"rows={len(r)}")

# ---- E3: recall am#1 / am#2 regression + hostile-query robustness ----------
runon ="ой, а что там... про спину?? она же, ну, плохо спала — да?"
st1, r1 = recall(runon)
top1 = r1[0]["text"] if r1 else ""
rec("E3a am#1 run-on punctuated -> acute top", st1 == 200 and "спала" in top1, f"top={top1[:40]!r}")

longq = ("слушай напомни пожалуйста я вот совсем забыла что я тебе рассказывала "
         "на прошлой неделе про то как я очень плохо спала всю ночь и у меня "
         "сильно болела спина тогда помнишь такое было")
st2, r2 = recall(longq)
top2 = r2[0]["text"] if r2 else ""
words = len(longq.split())
rec("E3b am#2 30+ word query -> acute top", st2 == 200 and words >= 30 and "спала" in top2,
    f"words={words} top={top2[:40]!r}")

hostile = ["?!.,;:—()...", "длинное " * 120, "AND OR NOT NEAR", '"unbalanced quote',
           "спала AND NOT диабет", "" ]
hostile_ok = True
for h in hostile:
    st, _ = recall(h if h else "   ")
    if st != 200:
        hostile_ok = False
        break
rec("E3c hostile queries never 500", hostile_ok, "all 200")

# ---- E4: usage rules (freshness follow-up, no chronic re-probe, abstention) -
st, mem1 = get_blob()
fu = [e for e in mem1["queue"] if str(e.get("id", "")).startswith("cp-fu-")]
fu_acute = any("F-acute" in e["id"] for e in fu)
fu_chronic = any("F-chronic" in e["id"] or "F-pref" in e["id"] for e in fu)
rec("E4a acute gets follow-up entry", fu_acute and not fu_chronic,
    f"fu={[e['id'] for e in fu]}")
st, mem2 = get_blob()
fu2 = [e for e in mem2["queue"] if str(e.get("id", "")).startswith("cp-fu-")]
rec("E4b follow-up armed once (gone next call)", len(fu2) == 0, f"fu2={[e['id'] for e in fu2]}")
st, r = recall("абракадабра посторонняя чепуха", 5)
rec("E4c abstention: irrelevant recall empty", r == [], f"facts={len(r)}")

# ---- E5: do_not_store honored + crypto-erase --------------------------------
secret_mem = {"profile": {"name": "Vera", "language": "ru"}, "queue": [
    fact("F-secret", "preference", "general", "мой пароль от банка это лето2026",
         extra={"do_not_store": True}),
]}
put_blob(secret_mem)
st, r = recall("пароль банка лето", 10)
leaked = any("пароль" in f["text"] for f in r)
rec("E5a do_not_store not persisted", not leaked, f"leaked={leaked}")
st_e, je = req("DELETE", f"/api/memory/{GUID}")
st_g, _ = req("GET", f"/{GUID}")
st_r, rr = recall("Vera спала спина", 10)
rec("E5b crypto-erase removes everything", st_e == 200 and je.get("removed") and st_g == 404 and rr == [],
    f"erase={je} get={st_g} recall={len(rr)}")

# ---- tally ------------------------------------------------------------------
passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\n=== Etap 3b AUTO: {passed}/{total} PASS ===")
sys.exit(0 if passed == total else 1)
