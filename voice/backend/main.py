# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""
Lukas voice service -- the call itself, over the Gemini Live API.

Full duplex: audio in -> model -> audio out, one websocket per call. Who is on
the line is decided before the socket is accepted, by a device credential the
family enrolled; there is no phrase to say and nothing the caller can be talked
into revealing.

Sessions, transcripts and cost accounting are local SQLite. What the companion
REMEMBERS about a person -- her profile and her queue -- lives in the control
plane, which is also the registry, so the two cannot drift apart.

This file is a monolith on purpose: a call is one continuous thing, and the
places where it goes wrong are between the steps rather than inside them.
"""
import os
import json
import asyncio
import uuid
import time
import aiosqlite
from pathlib import Path
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import httpx
import websockets

try:  # started as backend.main in the container, as main.py by the probes
    from backend import camera as cameramod
    from backend import faults as faultsmod
except ImportError:
    import camera as cameramod
    import faults as faultsmod


async def _ops_send(subject, body):
    """Hand a fault report to the control plane, which owns the mail credentials."""
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.post(f"{CORE_API_URL}/api/ops/notify",
                         json={"subject": subject, "body": body}, headers=_cp_headers())
    except Exception as e:
        print(f"[faults] could not report: {type(e).__name__}: {e}")


def report_fault(category, detail):
    """Fire and forget. A fault report must never be able to break a call."""
    try:
        faultsmod.report(category, detail, _ops_send)
    except Exception as e:
        print(f"[faults] report failed: {type(e).__name__}: {e}")


def log_fault(category, message):
    """Print it and report it in one breath.

    Every one of these lines existed already and was read by nobody. The point is not
    more logging; it is that a failure now has to travel somewhere a person will see it.
    """
    print(message)
    report_fault(category, message)
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, RedirectResponse

# --- Config ---
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-live-preview")
# Post-call memory extraction (text JSON). gemini-2.5-flash was discontinued
# for new projects; default to Gemini 3.1 flash-lite with reasoning OFF.
GEMINI_EXTRACT_MODEL = os.environ.get("GEMINI_EXTRACT_MODEL", "gemini-3.1-flash-lite")
# Lazy release notes: announced ONCE to a recipient when the version marker changes.
RELEASE_NOTES = {
    "version": os.environ.get("RELEASE_NOTES_VERSION", "1.1.0-rc2"),
    "lang": os.environ.get("RELEASE_NOTES_LANG", "uk"),
    "text": os.environ.get("RELEASE_NOTES_TEXT",
        "До речі, у мене з'явилося дещо нове: тепер я вмію перекладати наживо. Скажи «перекладай німецькою», і я перекладатиму все, що ти кажеш, а коли закінчимо, просто скажи «досить перекладати». І зв'язок тепер надійніший."),
}


# What a CAREGIVER is told when the version changes. Deliberately different from the
# note she hears: she is told what she can now do, he is told what changed in the product
# he is responsible for. Fed to the model as facts to say in his language, briefly, not
# read out as a wall of text.
CAREGIVER_NOTES = {
    "version": os.environ.get("CAREGIVER_NOTES_VERSION", "1.1.0-rc6"),
    "points": os.environ.get("CAREGIVER_NOTES_TEXT", "; ".join([
        "the family alert now understands context: a judge reads each line and decides "
        "whether an emergency is happening to the speaker, so a neighbour's heart attack "
        "no longer pages you, and a fall or 'I do not want to live' no longer stays silent "
        "(recall went from 0.25 to 0.92)",
        "asked to repeat, Lukas now says the same words again instead of paraphrasing",
        "you can sign in by voice as yourself and sign out again, so one browser can be "
        "used by both of you",
        "you can hear what is new with everyone you look after, and leave a message that "
        "will be spoken to them at their next call",
        "she can ask her family to call her, and Lukas suggests she tell them herself first",
        "the question before deleting a conversation is now spoken by the server, in fixed "
        "words, so the model cannot claim it is unable to delete",
    ])),
}


# --- Interpreter mode (task #2778): deterministic enter/exit detection ---------
_IL_LANG = {"англ": "en", "english": "en", "немец": "de", "german": "de", "deutsch": "de",
            "француз": "fr", "french": "fr", "испан": "es", "spanish": "es", "итальян": "it",
            "italian": "it", "украин": "uk", "ukrain": "uk", "польск": "pl", "polish": "pl",
            "русск": "ru", "russian": "ru", "иврит": "he", "hebrew": "he", "арабск": "ar",
            "arabic": "ar", "китайск": "zh", "chinese": "zh", "турецк": "tr", "turkish": "tr"}
_IL_NAME = {"en": "English", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
            "uk": "Ukrainian", "pl": "Polish", "ru": "Russian", "he": "Hebrew", "ar": "Arabic",
            "zh": "Chinese", "tr": "Turkish"}
_IL_STOP = ["хватит", "хватить", "стоп", "отключи", "выключи", "выйди", "выйти", "закончи",
            "заканчивай", "перестань", "прекрати", "останови", "больше не переводи", "не переводи",
            "enough", "stop", "exit", "quit", "turn off", "cancel", "finish"]
_IL_CTX = ["перевод", "переводить", "переводи", "переводчик", "переводом", "режим", "интерпрет",
           "translat", "interpret", "mode"]
_IL_WAKE = ["лукас", "lukas"]
# WHY THE ENTER RULE IS NARROW NOW (#2981). "Переведите на немецкий" is how anyone asks
# for ONE phrase, and the old rule -- an enter-root plus any language name -- read it as
# a request to become a silent two-way interpreter. On 2026-07-28 Нина asked for one shop
# phrase, was switched into the mode, and was answered "я не могу быть переводчиком".
# Russian aspect carries the difference and we use it: perfective "переведи/переведите"
# is one phrase and must never switch anything; imperfective "переводи/переводите" is
# "keep translating". Anything else has to name the mode outright.
_IL_MODE = ["переводчик", "режим", "interpreter", "translation mode", "interpret mode"]
_IL_CONT_EN = ["translate everything", "translate all", "translate whatever",
               "interpret everything"]
_IL_CONT_RU = ("переводи", "переводите")   # whole words only: "переводил стихи" is a story
# "всё" is absent on purpose: the normalizer folds ё into е before anything is compared.
_IL_ALL = ("все", "everything", "whatever", "all")
_interp_persist = {}  # uid -> {on,lang,ts}: keep interpreter mode across quick reconnects


def _il_norm(t):
    import re as _re
    t = (t or "").casefold().replace("\u0451", "\u0435")
    t = _re.sub(r"[^0-9a-z\u0430-\u044f\s]", " ", t, flags=_re.UNICODE)
    return " ".join(t.split())


def _detect_interpreter(text):
    n = _il_norm(text)
    if not n:
        return (None, None)
    words = n.split()
    has_stop = any(r in n for r in _IL_STOP)
    has_ctx = any(r in n for r in _IL_CTX)
    has_wake = any(w in words[:2] for w in _IL_WAKE)
    if has_stop and (has_ctx or has_wake):
        return ("exit", None)
    has_mode = any(r in n for r in _IL_MODE)
    has_cont = any(w in _IL_CONT_RU for w in words) or any(p in n for p in _IL_CONT_EN)
    has_all = any(a in words for a in _IL_ALL)
    lang = next((v for k, v in _IL_LANG.items() if k in n), None)
    # A standing mode needs either its name ("режим переводчика", "be my interpreter") or
    # a continuous verb with something to translate ("переводи всё", "переводи на немецкий").
    if not has_stop and (has_mode or (has_cont and (lang or has_all))):
        return ("enter", lang or "en")
    return (None, None)
DB_PATH = os.environ.get("DB_PATH", "/data/voice.db")
ADMIN_TOKEN = os.environ.get("LUKAS_ADMIN_TOKEN", "")
# LUKAS_ACCESS_PHRASE and VOICE_ACCESS_MODE=phrase are gone. In that mode the secret
# was written verbatim into the system prompt and the language model was asked to
# judge whether the caller had said it, with explicit latitude for mis-hearings --
# which put the model in the security path the architecture promises it is not in,
# and made every prompt-extraction technique an access technique. It was the CODE
# default; only the shipped compose files set the safer mode.
VOICE_REQUIRE_ENROLLMENT_NOTE = "identity comes from the device cookie; see cp_resolve_device"
# Retained only as a product-shape flag for family-message delivery below; it no
# longer selects an authentication path, because there is only one.
VOICE_ACCESS_MODE = "registry"
# Break-glass (safety, cat 7): deterministic multilingual distress detection.
# Curated SPECIFIC phrases (no over-generic single words) -- tune as needed.
_BG_PHRASES = [
    "болит в груди", "боль в груди", "давит в груди", "не могу дышать", "тяжело дышать", "задыхаюсь",
    "не могу встать", "теряю сознание", "вызовите скорую", "вызвать скорую", "вызови скорую",
    "инфаркт", "инсульт", "я упал", "я упала", "упала и не могу", "упал и не могу",
    "болить в грудях", "не можу дихати", "не можу встати", "викличте швидку", "я впав", "я впала",
    "chest pain", "cant breathe", "can t breathe", "cannot breathe", "cant get up", "can t get up",
    "call an ambulance", "call ambulance", "heart attack", "i fell", "ive fallen", "i have fallen",
    "i feel faint", "passing out",
]
def _is_distress(text):
    import re as _r
    n = " ".join(_r.sub(r"[^\w\s]", " ", (text or "").lower()).split())
    return any(p in n for p in _BG_PHRASES)


# The list above was the WHOLE safety net until it was measured (#2798): recall 0.250,
# precision 0.375 on 26 labelled utterances. It is silent on "у меня отнялась рука", on
# "лежу на полу и не могу подняться" (the exact event this product exists for) and on
# "я больше не хочу жить"; it emails the family when she talks about a NEIGHBOUR's heart
# attack, because a substring cannot tell whose emergency it is or when it happened.
#
# So the list stays as the instant trigger -- it costs nothing and fires in the same
# second -- and a narrow judge reads each caller turn behind it, ASYNCHRONOUSLY, so the
# conversation gains no latency from a safety net that is allowed to be a second late.
BG_JUDGE = os.environ.get("LUKAS_BG_JUDGE", "on").strip().lower() != "off"
BG_JUDGE_MODEL = os.environ.get("LUKAS_BG_JUDGE_MODEL", "").strip() or GEMINI_EXTRACT_MODEL

_BG_JUDGE_PROMPT = """You read one line spoken by an older adult to a voice companion, with the previous lines only as context. Decide ONE thing: is an emergency happening to THE SPEAKER, RIGHT NOW, such that her family should be alerted this minute.

Answer yes for: a medical emergency she is having (chest pain, breathing, stroke signs, uncontrolled bleeding, a fall she cannot get up from, losing consciousness, a dangerous medication mistake she just made), or her saying she does not want to live.

Answer no for: an illness of somebody else, an event in the past that is over, a doctor's instruction repeated back, something from a film or the news, a figure of speech ("сердце разрывается", "умираю как хочу пирогов", "задыхаюсь от смеха"), ordinary aches she is describing calmly, sadness or loneliness. Sadness is not an emergency: a family that gets an alert every time she is low will ignore the one that matters.

If you are unsure whether it is happening to her now, answer no. A false alarm costs a family's attention; this decision is checked every turn, so a real emergency will be said again in the next line.

Context (earlier lines, may be empty):
%s

The line to judge:
%s

Reply with JSON only: {"emergency": true/false, "kind": "medical"|"fall"|"self_harm"|"none"}"""


async def judge_distress(phrase: str, context: str = "") -> dict:
    """One boolean from a cheap model. Never raises: a judge that fails must not take
    the call down, it just leaves the substring list in charge, which is where we were."""
    if not (BG_JUDGE and GOOGLE_API_KEY and (phrase or "").strip()):
        return {"emergency": False, "kind": "none", "ok": False}
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (BG_JUDGE_MODEL, GOOGLE_API_KEY))
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(url, json={
                "contents": [{"parts": [{"text": _BG_JUDGE_PROMPT % (context[-600:], phrase)}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingBudget": 0}},
            })
        d = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        return {"emergency": bool(d.get("emergency")), "kind": str(d.get("kind") or "none"), "ok": True}
    except Exception as e:
        print("[break-glass judge] %s" % type(e).__name__)
        return {"emergency": False, "kind": "none", "ok": False}
_CONSENT_JUDGE_PROMPT = """An older adult has just been told, out loud, what a voice companion does with what they say: it remembers their conversations, shares short updates with their family, the family can read what was said, recordings are kept about a month, and it will get help in an emergency. They were then asked whether that is okay.

Read their reply and decide what it is.

"yes" -- they agreed. Plain agreement counts even if brief or informal ("да", "хорошо", "ладно", "конечно", "не против", "пусть будет").
"no" -- they refused, or said they do not want that, or asked for it to be turned off.
"unclear" -- ANYTHING else. This includes: their name, a greeting, a question back, a change of subject, thinking aloud, a comment about the weather, "не знаю", "посмотрим", or a reply that answers some different question. If you are not certain they were answering THIS question, it is "unclear".

Default to "unclear". Recording agreement that was never given is far worse than asking again.

Their reply:
%s

Reply with JSON only: {"answer": "yes"|"no"|"unclear"}"""


def spoken_match(announce_text: str, said: str, threshold: float = 0.6) -> bool:
    """Did this spoken line actually deliver that queued message?

    The model is told to pass an announce on "in your own words", so there is no exact
    string to look for. Compare the distinctive words instead, by PREFIX, because
    Russian inflects everything: "пояс для плавания" comes back as "пояс для плавания",
    "про пояс", "пояса". Five characters is enough to survive an ending and short
    enough not to demand one.

    Deliberately biased towards NOT matching. A miss costs one repetition on the next
    call, which is mildly annoying; a false match spends the entry and the message is
    never said, which is the failure this whole change exists to remove."""
    import re as _re
    words = [w.lower() for w in _re.findall(r"\w+", announce_text or "", _re.UNICODE) if len(w) >= 4]
    if len(words) < 2:
        return False                      # too little to be sure of anything
    hay = " ".join(w.lower() for w in _re.findall(r"\w+", said or "", _re.UNICODE))
    if not hay:
        return False
    hits = sum(1 for w in words if w[:5] in hay)
    return (hits / len(words)) >= threshold


_INTENT_JUDGE_PROMPT = """You read one line spoken by an older adult to a voice companion. Decide whether she is ASKING THE COMPANION TO DO one specific thing, and which.

The choices, and nothing else counts:

"delete_conversation" -- she wants a past conversation erased. She may point at it by number ("delete the second one"), by recency ("delete the last one", "erase what we just said"), or from a list that was read to her a moment ago.
"confirm_yes" -- she is agreeing to something she was just asked. Plain agreement in any language, however brief.
"confirm_no" -- she is refusing, declining, or telling you to stop.
"logout" -- she says this is not her account, or asks to be signed out, or asks you to forget who you think she is.
"repeat" -- she did not hear and wants the last thing said again.
"interpreter_on" -- she wants you to translate between her language and another one. Put the OTHER language in "language" as an ISO 639-1 code.
"interpreter_off" -- she wants translation to stop.
"none" -- ANYTHING else. Ordinary conversation, a question, a story, a complaint, thinking aloud, silence rendered as words.

Default hard to "none". These are commands that change or erase things, and reading one into an ordinary sentence is worse than missing one: she can always repeat herself, but she cannot un-delete a conversation. If she is TALKING ABOUT deleting rather than asking for it ("I wish I could forget that day"), that is "none".

For delete_conversation only, say which one:
  "number" -- the number she said, if she said one
  "position" -- 1-based position in the list just read to her, if she pointed at one ("the second one")
  "last" -- true if she meant the most recent conversation
Leave them null / false when she did not say.

%s

The line to judge:
%s

Reply with JSON only: {"intent": "...", "number": null, "position": null, "last": false, "language": null}"""


_ANSWER_JUDGE_PROMPT = """An older adult has just been asked a yes-or-no question by a voice companion. Read her reply and decide what it is.

"yes" -- she agreed. Any form of agreement counts, however brief, in any language, including one that repeats the action back ("yes, delete it", "sí, bórrala", "давай, удаляй").
"no" -- she refused, declined, changed her mind, or asked to stop.
"unclear" -- anything else: a question back, a change of subject, thinking aloud, or a reply that answers something other than what she was asked.

Default to "unclear". Acting on a maybe is worse than asking her again.

Her reply:
%s

Reply with JSON only: {"answer": "yes"|"no"|"unclear"}"""


_SAY_CACHE = {}


async def say_in(text_en: str, language: str) -> str:
    """Render one sentence the SERVER speaks into the caller's language.

    Only ever called on our own fixed sentences, never on anything the model produced.
    Falls back to the English original, which is a worse experience and not a wrong one.
    Cached: the same handful of sentences recur for the life of the process."""
    lang = (language or "").strip()
    if not lang or not text_en:
        return text_en
    if lang.lower().startswith(("en", "english")):
        return text_en
    key = (text_en, lang.lower())
    if key in _SAY_CACHE:
        return _SAY_CACHE[key]
    if not GOOGLE_API_KEY:
        return text_en
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (BG_JUDGE_MODEL, GOOGLE_API_KEY))
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(url, json={
                "contents": [{"parts": [{"text":
                    "Translate this sentence into %s, for an older adult to hear spoken aloud. "
                    "Keep it as short and plain as the original, keep any numbers exactly as they "
                    "are, and reply with the translation and nothing else.\n\n%s" % (lang, text_en)}]}],
                "generationConfig": {"thinkingConfig": {"thinkingBudget": 0}},
            })
        out = (r.json()["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
        if out:
            _SAY_CACHE[key] = out
            return out
    except Exception as e:
        print("[say_in] %s -- falling back to English" % type(e).__name__)
    return text_en


async def judge_answer(phrase: str) -> dict:
    """Yes / no / unclear, for a question the server has already asked out loud.

    Deliberately not judge_intent with a flag: when a confirmation is pending, the only
    answers that exist are yes and no, and a two-way question is answered more steadily
    than a seven-way one. The same phrase was classified two different ways by the wider
    judge on consecutive runs."""
    if not (GOOGLE_API_KEY and (phrase or "").strip()):
        return {"answer": "unclear", "ok": False}
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (BG_JUDGE_MODEL, GOOGLE_API_KEY))
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(url, json={
                "contents": [{"parts": [{"text": _ANSWER_JUDGE_PROMPT % phrase}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingBudget": 0}},
            })
        d = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        a = str(d.get("answer") or "unclear").strip().lower()
        return {"answer": a if a in ("yes", "no") else "unclear", "ok": True}
    except Exception as e:
        print("[answer judge] %s -- treating as unclear" % type(e).__name__)
        return {"answer": "unclear", "ok": False}


async def judge_intent(phrase: str, just_listed: bool = False, awaiting_confirm: bool = False) -> dict:
    """What the caller is asking the companion to DO, in any language.

    The word lists this replaces cover Russian and Ukrainian. They stay as the instant
    path for those two, because they cost nothing and answer in the same breath; this
    runs when they find nothing, which for a Russian speaker is almost never and for
    everyone else is always.

    Never raises, and a failure means "none": the failure mode of this judge has to be
    that nothing happens, not that something is deleted."""
    if not (GOOGLE_API_KEY and (phrase or "").strip()):
        return {"intent": "none", "ok": False}
    _ctx = ("A list of her conversations was read out to her a moment ago, so she may be pointing at one of them."
            if just_listed else "No list has been read to her, so a bare position like \"the second one\" is probably not about conversations.")
    if awaiting_confirm:
        # She was asked a yes/no question a moment ago and this is her answer. Without
        # this, "yes, delete it" reads as a fresh request to delete rather than as the
        # agreement it is -- true of the words, false of the moment.
        _ctx += ("\nShe has JUST been asked a yes-or-no question by the companion and this line is her "
                 "answer to it. If it agrees in any way -- even if she repeats the action back, as in "
                 "\"yes, delete it\" -- it is confirm_yes. If it refuses in any way it is confirm_no. "
                 "Do not read her answer as a new request.")
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (BG_JUDGE_MODEL, GOOGLE_API_KEY))
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(url, json={
                "contents": [{"parts": [{"text": _INTENT_JUDGE_PROMPT % (_ctx, phrase)}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingBudget": 0}},
            })
        d = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        _i = str(d.get("intent") or "none").strip().lower()
        if _i not in ("delete_conversation", "confirm_yes", "confirm_no", "logout",
                      "repeat", "interpreter_on", "interpreter_off"):
            _i = "none"
        def _int_or_none(v):
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        _num, _pos = _int_or_none(d.get("number")), _int_or_none(d.get("position"))
        if not just_listed and _pos is not None and _num is None:
            # A position is only meaningful against a list that was read out. With no
            # list, "the second conversation" can only have meant number two.
            _num, _pos = _pos, None
        return {"intent": _i, "number": _num,
                "position": _pos, "last": bool(d.get("last")),
                "language": (str(d.get("language")).strip().lower()[:5] if d.get("language") else None),
                "ok": True}
    except Exception as e:
        print("[intent judge] %s -- treating as none" % type(e).__name__)
        return {"intent": "none", "ok": False}


# The two languages the word lists actually cover. A caller speaking either of them
# never waits for a model call; the lists answer instantly and this stays empty. The
# set is frozen on purpose -- extending it means writing another word list, which is
# what the judge exists to stop.
LIST_LANGUAGES = ("ru", "uk", "\u0440\u0443", "\u0443\u043a")


def _lists_cover(language: str) -> bool:
    return (language or "").strip().lower().startswith(LIST_LANGUAGES)


async def detect_confirm(text, language="", awaiting=True):
    """yes / no / None. List first, judge second."""
    _fast = _detect_confirm(text)
    if _fast is not None or _lists_cover(language):
        return _fast
    a = (await judge_answer(text)).get("answer")
    return a if a in ("yes", "no") else None


async def detect_delete(text, just_listed=False, language=""):
    """Which conversation to delete, on the contract _detect_delete already returns."""
    _fast = _detect_delete(text, just_listed=just_listed)
    if _fast is not None or _lists_cover(language):
        return _fast
    return intent_to_delete_target(await judge_intent(text, just_listed=just_listed))


async def detect_logout(text, language=""):
    if _detect_logout(text) or _lists_cover(language):
        return _detect_logout(text)
    return (await judge_intent(text)).get("intent") == "logout"


async def detect_repeat_request(text, language=""):
    if _detect_repeat_request(text) or _lists_cover(language):
        return _detect_repeat_request(text)
    return (await judge_intent(text)).get("intent") == "repeat"


async def detect_interpreter(text, language=""):
    """(mode, lang): mode is 'enter' | 'exit' | None."""
    _mode, _lang = _detect_interpreter(text)
    if _mode is not None or _lists_cover(language):
        return _mode, _lang
    v = await judge_intent(text)
    if v.get("intent") == "interpreter_on":
        return "enter", (v.get("language") or None)
    if v.get("intent") == "interpreter_off":
        return "exit", None
    return None, None


def intent_to_delete_target(v: dict):
    """Map the judge's answer onto the contract _detect_delete already returns:
    a positive number is a spoken conversation number, 0 is the most recent one, a
    negative number is a position in the list just read (-1 = the first read out)."""
    if (v or {}).get("intent") != "delete_conversation":
        return None
    if v.get("number") is not None and v["number"] > 0:
        return v["number"]
    if v.get("position") is not None and v["position"] > 0:
        return -v["position"]
    if v.get("last"):
        return 0
    return None


async def judge_consent(phrase: str) -> dict:
    """Is this reply actually an answer to the consent question?

    WHY THIS EXISTS: the first version of the capture stored whatever the caller said
    next, whatever it was. The greeting asked two things at once -- the name and the
    disclosure -- and a caller who answered the first one ended up in the registry with
    his own first name recorded as his consent, marked disclosed, with a version stamp
    on it. The registry then read as though he had agreed to something he was never
    asked. Nothing downstream could tell the difference.

    Never raises, and a failed judge returns "unclear": if we cannot tell, we do not
    record. The cost of that is asking her once more."""
    if not (GOOGLE_API_KEY and (phrase or "").strip()):
        return {"answer": "unclear", "ok": False}
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (BG_JUDGE_MODEL, GOOGLE_API_KEY))
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(url, json={
                "contents": [{"parts": [{"text": _CONSENT_JUDGE_PROMPT % phrase}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingBudget": 0}},
            })
        d = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        a = str(d.get("answer") or "unclear").strip().lower()
        return {"answer": a if a in ("yes", "no") else "unclear", "ok": True}
    except Exception as e:
        print("[consent judge] %s -- treating as unclear" % type(e).__name__)
        return {"answer": "unclear", "ok": False}


MAX_SESSIONS_PER_HOUR = int(os.environ.get("LUKAS_MAX_SESSIONS_HOUR", "20"))
# Speech language: empty = model auto-detects (multilingual); e.g. "ru-RU" pins it.
# Replaces the hardcoded en-US lock inherited from the office deployment --
# Lukas serves RU/UK-first elderly users (Etap 0, task #2750).
VOICE_LANGUAGE_CODE = os.environ.get("VOICE_LANGUAGE_CODE", "").strip()
VOICE_DEFAULT_LANGUAGE = os.environ.get("VOICE_DEFAULT_LANGUAGE", "English").strip() or "English"

# Node voice identity (rebrandable -- replaces Lukas branding)
ASSISTANT_NAME = os.environ.get("ASSISTANT_NAME", "assistant")
# Internal label for the assistant's turns in the stored transcript
BOT_LABEL = "ASSISTANT"
_BOT_PREFIX = BOT_LABEL + ": "

# Node memory companion (Mesh) -- user memory lives here, not in local
# SQLite (planner #2008). On a node this resolves to the memory-service
# container on the same docker network; the companion runs AUTH_REQUIRED=
# false so MESH_API_KEY is normally empty. Same convention as brin/dispatcher.
MESH_API_URL = os.environ.get("MESH_API_URL", "http://localhost:8000").rstrip("/")
MESH_WORKSPACE = os.environ.get("MESH_WORKSPACE", "voice")
MESH_API_KEY = os.environ.get("MESH_API_KEY", "")
MESH_TIMEOUT = float(os.environ.get("MESH_TIMEOUT", "5"))



INPUT_PRICE = 3.0     # $ per 1M input audio tokens
OUTPUT_PRICE = 12.0   # $ per 1M output audio tokens
BYTES_PER_TOKEN_IN = 800
BYTES_PER_TOKEN_OUT = 1200

VOICES = {
    "aoede": {"id": "Aoede", "desc": "warm female", "lang": "multilingual"},
    "charon": {"id": "Charon", "desc": "deep male", "lang": "multilingual"},
    "fenrir": {"id": "Fenrir", "desc": "calm male", "lang": "multilingual"},
    "kore": {"id": "Kore", "desc": "bright female", "lang": "multilingual"},
    "puck": {"id": "Puck", "desc": "friendly male", "lang": "multilingual"},
    "orus": {"id": "Orus", "desc": "steady male", "lang": "multilingual"},
    "leda": {"id": "Leda", "desc": "gentle female", "lang": "multilingual"},
}
FRONTEND_DIR = Path(__file__).parent.parent / "frontend"



def validate_uid(uid: str) -> str:
    """Validate UID is a proper UUID format."""
    try:
        return str(uuid.UUID(uid))
    except (ValueError, AttributeError):
        return str(uuid.uuid4())

# --- Database ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                uid TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                preferences TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                uid TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_s REAL DEFAULT 0,
                input_bytes INTEGER DEFAULT 0,
                output_bytes INTEGER DEFAULT 0,
                input_tokens REAL DEFAULT 0,
                output_tokens REAL DEFAULT 0,
                cost REAL DEFAULT 0,
                turns INTEGER DEFAULT 0,
                voice TEXT DEFAULT 'Aoede',
                FOREIGN KEY (uid) REFERENCES users(uid)
            );
            CREATE TABLE IF NOT EXISTS logs (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                ts TEXT NOT NULL,
                direction TEXT NOT NULL,
                msg_type TEXT NOT NULL,
                size_bytes INTEGER DEFAULT 0,
                text_content TEXT DEFAULT '',
                FOREIGN KEY (session_id) REFERENCES sessions(id)
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_uid ON sessions(uid);
            CREATE INDEX IF NOT EXISTS idx_logs_session ON logs(session_id);
        """)


async def migrate_db():
    """Add new columns if not exist."""
    async with aiosqlite.connect(DB_PATH) as db:
        cols = [r[1] for r in await db.execute_fetchall("PRAGMA table_info(users)")]
        if "memory" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN memory TEXT DEFAULT '{}'")
            print("[DB] Added memory column")
        if "verified" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN verified INTEGER DEFAULT 0")
            print("[DB] Added verified column")
        # Conversation journal (#2802). seq is the number the recipient says out loud
        # ("удали разговор 351"); summary keeps the spoken list independent of the
        # memory queue, whose summaries carry max_shows 3 and get dropped by
        # cleanup_memory -- a list built on the queue would lose old calls silently.
        # deleted_at tombstones a deleted conversation so its number is retired and
        # never reused; the gap in the numbering is itself an audit trail.
        scols = [r[1] for r in await db.execute_fetchall("PRAGMA table_info(sessions)")]
        # profile_delta: which profile fields THIS call wrote, so deleting the call
        # can take them back out. The profile is a merged dict with no provenance;
        # without this a deleted fact survives there (caught by criterion C5).
        for _c, _decl in (("seq", "INTEGER"), ("summary", "TEXT DEFAULT ''"),
                          ("deleted_at", "TEXT"), ("profile_delta", "TEXT")):
            if _c not in scols:
                await db.execute(f"ALTER TABLE sessions ADD COLUMN {_c} {_decl}")
                print(f"[DB] Added sessions.{_c}")
        # One-time backfill: number the sessions that predate this change, per uid in
        # chronological order, so the recipient's existing history is addressable
        # immediately instead of starting from her next call.
        _missing = await db.execute_fetchall("SELECT COUNT(*) FROM sessions WHERE seq IS NULL")
        if _missing and _missing[0][0]:
            _rows = await db.execute_fetchall(
                "SELECT id, uid FROM sessions WHERE seq IS NULL ORDER BY uid, started_at")
            _counters = {}
            for _sid, _suid in _rows:
                _counters[_suid] = _counters.get(_suid, 0) + 1
                await db.execute("UPDATE sessions SET seq=? WHERE id=?", (_counters[_suid], _sid))
            print(f"[DB] Backfilled seq for {len(_rows)} sessions")
        await db.commit()


async def get_or_create_user(uid: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        row = await db.execute_fetchall("SELECT * FROM users WHERE uid = ?", (uid,))
        if row:
            await db.execute("UPDATE users SET last_seen = ? WHERE uid = ?", (now, uid))
            await db.commit()
            r = dict(row[0])
            r["preferences"] = json.loads(r["preferences"] or "{}")
            return r
        else:
            await db.execute(
                "INSERT INTO users (uid, name, preferences, created_at, last_seen) VALUES (?, '', '{}', ?, ?)",
                (uid, now, now)
            )
            await db.commit()
            return {"uid": uid, "name": "", "preferences": {}, "verified": 0, "created_at": now, "last_seen": now}


async def update_user(uid: str, name: str = None, preferences: dict = None, verified: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        if name is not None:
            await db.execute("UPDATE users SET name = ? WHERE uid = ?", (name[:100], uid))
        if preferences is not None:
            await db.execute("UPDATE users SET preferences = ? WHERE uid = ?", (json.dumps(preferences), uid))
        if verified is not None:
            await db.execute("UPDATE users SET verified = ? WHERE uid = ?", (verified, uid))
        await db.commit()


# --- Memory (node memory companion) ---
# A user's memory is one Mesh document in the node memory companion. The
# GUID is derived from the user's UUID, so the document can be fetched
# and upserted without a lookup. The document body is the Lukas
# {profile, queue} JSON verbatim -- a shim, per the #2008 plan; the rest
# of the memory pipeline (migrate/cleanup/extract/build_system_prompt) is
# storage-agnostic and unchanged. If the companion is unreachable, a call
# degrades to in-session-only memory rather than failing.

def _mesh_headers() -> dict:
    """Headers for the memory store.

    The store IS the control plane (memory.py is mounted there), and the control
    plane authenticates its own voice service by a shared secret in X-Lukas-Service,
    not by the standalone Mesh key. Sending only the Mesh key got a 401 on every load
    and every save the moment memory was pointed at a control plane that actually
    checks -- which production, running older code without cpauth, never did. Both
    headers go out: the service token for the control plane, the Mesh key for a
    standalone Mesh if someone runs one.
    """
    h = {"X-Workspace": MESH_WORKSPACE}
    if MESH_API_KEY:
        h["X-API-Key"] = MESH_API_KEY
    if CP_SERVICE_TOKEN:
        h["X-Lukas-Service"] = CP_SERVICE_TOKEN
    return h


def _memory_guid(uid: str) -> str:
    """Deterministic Mesh GUID for a user's memory document.

    uid is a validated UUID; the first 16 hex chars give the canonical
    20-char `doc_` GUID -- matches Mesh's ^doc_[0-9a-f]{8,32}$ pattern
    and fits the guid VARCHAR(32) column."""
    return "doc_" + uuid.UUID(uid).hex[:16]


async def get_user_memory(uid: str) -> dict:
    """Load a user's memory document from the node memory companion.

    A FAILED load is marked, not disguised as an empty one. Previously any error --
    a timeout, an unreachable companion, a lookup bug -- returned empty memory, the
    session carried on as if the person were a stranger, and at the end it SAVED
    that emptiness over everything she had ever told us. A transient failure became
    permanent data loss. Callers must check _load_failed before persisting."""
    try:
        guid = _memory_guid(uid)
        async with httpx.AsyncClient(timeout=MESH_TIMEOUT) as client:
            resp = await client.get(f"{MESH_API_URL}/{guid}", headers=_mesh_headers())
        if resp.status_code == 404:
            return {"profile": {}, "queue": []}   # genuinely new person
        resp.raise_for_status()
        memory = json.loads(resp.json().get("content", "") or "{}")
        return migrate_memory_format(memory)
    except Exception as e:
        log_fault("memory could not be read or written", f"[Memory] Mesh load FAILED for {uid[:8]} ({MESH_API_URL}): {type(e).__name__}: {e}"
              f" -- running without memory this call, and NOT saving over it", flush=True)
        return {"profile": {}, "queue": [], "_load_failed": True}


async def save_user_memory(uid: str, memory: dict):
    """Persist a user's memory document to the node memory companion.

    Refuses to write memory that was never successfully read. This is the guard that
    would have prevented the profile loss: without it, one failed GET is enough to
    erase a person's history on the following PUT."""
    if memory.get("_load_failed"):
        print(f"[Memory] REFUSING to save for {uid[:8]}: this memory was never loaded, "
              f"writing it would erase what is stored", flush=True)
        return
    try:
        guid = _memory_guid(uid)
        payload = {
            "content": json.dumps(memory, ensure_ascii=False),
            "tags": ["type:voice-memory", f"uid:{uid}", "agent:voice-service"],
            "source": "voice",
        }
        async with httpx.AsyncClient(timeout=MESH_TIMEOUT) as client:
            resp = await client.put(f"{MESH_API_URL}/doc/{guid}",
                                    json=payload, headers=_mesh_headers())
        resp.raise_for_status()
    except Exception as e:
        log_fault("memory could not be read or written", f"[Memory] Mesh save failed for {uid[:8]} ({MESH_API_URL}): {type(e).__name__}: {e}")



def migrate_memory_format(memory: dict) -> dict:
    """Lazy migration: convert old 3-layer format to unified queue."""
    if "queue" in memory:
        return memory  # already migrated

    queue = []
    now_iso = datetime.now(timezone.utc).isoformat()

    # short_term -> remind
    for e in memory.get("short_term", []):
        queue.append({
            "id": str(uuid.uuid4()),
            "direction": "remember", "subtype": "remind",
            "category": "general", "text": e.get("fact", ""),
            "created": e.get("created", now_iso),
            "expires": e.get("expires"),
            "max_shows": 5, "shown_count": 0, "status": "active"
        })

    # long_term -> learn (no expires) or remind (with expires)
    for e in memory.get("long_term", []):
        has_exp = bool(e.get("expires"))
        queue.append({
            "id": str(uuid.uuid4()),
            "direction": "remember",
            "subtype": "remind" if has_exp else "learn",
            "category": e.get("tags", ["general"])[0] if e.get("tags") else "general",
            "text": e.get("fact", ""),
            "created": e.get("created", now_iso),
            "expires": e.get("expires") if has_exp else None,
            "max_shows": 5 if has_exp else None,
            "shown_count": 0, "status": "active"
        })

    # last_conversations -> system/conversation_summary
    for e in memory.get("last_conversations", []):
        queue.append({
            "id": str(uuid.uuid4()),
            "direction": "notify", "subtype": "system",
            "category": "conversation_summary",
            "text": e.get("summary", ""),
            "created": e.get("date", now_iso),
            "expires": None, "max_shows": 3,
            "shown_count": 0, "status": "active"
        })

    return {"profile": memory.get("profile", {}), "queue": queue}

def cleanup_memory(memory: dict) -> dict:
    """Clean up expired/done/shown-out queue entries."""
    now = datetime.now(timezone.utc).isoformat()
    queue = memory.get("queue", [])

    cleaned = []
    seen_learn = {}  # category -> index in cleaned (for dedup)

    for entry in queue:
        # Skip done
        if entry.get("status") in ("done", "expired"):
            continue
        # Skip shown-out (except learn which has no max_shows)
        if entry.get("max_shows") is not None and entry.get("shown_count", 0) >= entry["max_shows"]:
            continue
        # Skip remind entries scheduled for later (next_show)
        if entry.get("next_show") and entry["next_show"] > now:
            if entry.get("subtype") == "remind":
                continue
        # Mark expired: reminds as "missed" for prompt, others removed
        if entry.get("expires") and entry["expires"] < now:
            if entry.get("subtype") == "remind":
                entry["_missed"] = True
            else:
                continue

        # LEARN: deduplicate (keep newest). Typed facts (acute/chronic/preference)
        # dedup by normalized TEXT so distinct facts sharing a category both
        # survive; legacy untyped learns keep the original per-category dedup.
        if entry.get("subtype") == "learn":
            entry["expires"] = None  # enforce never-expires
            _ft = entry.get("fact_type")
            if _ft in ("acute", "chronic", "preference"):
                dkey = "t:" + " ".join((entry.get("text") or "").lower().split())
            else:
                dkey = "c:" + entry.get("category", "general")
            if dkey in seen_learn:
                old_idx = seen_learn[dkey]
                if entry.get("created", "") > cleaned[old_idx].get("created", ""):
                    cleaned[old_idx] = entry
                continue
            seen_learn[dkey] = len(cleaned)

        cleaned.append(entry)

    # Cap at 100
    if len(cleaned) > 100:
        cleaned = cleaned[-100:]

    memory["queue"] = cleaned
    return memory


async def extract_memory_from_session(uid: str, thinking_texts: list, transcript: list = None, session_id: str = ""):
    """After session ends, extract structured memory from thinking texts + user transcript.

    session_id stamps every entry this call creates with the conversation it came
    from. WHY: without the stamp "delete conversation 351" can only drop the
    transcript -- the facts extracted from that call survive and resurface on the
    next one, i.e. a deletion that does not delete. The recipient must be able to
    erase her own conversation for real (ACL AI principle 1; tasks #2796/#2802).
    Entries written before this change carry no stamp and stay deletable only via
    the whole-memory erase; that limitation is documented, not hidden.
    """
    if not thinking_texts and not transcript:
        return

    memory = await get_user_memory(uid)
    profile = memory.get("profile", {})
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now_iso = datetime.now(timezone.utc).isoformat()

    all_thinking = "\n---\n".join(thinking_texts[-30:]) if thinking_texts else ""

    # User's actual words from browser SpeechRecognition
    user_transcript = ""
    if transcript:
        # Merge syllable fragments into coherent lines
        merged = []
        current_speaker = None
        current_text = ""
        for line in transcript:
            if line.startswith("USER: "):
                if current_speaker and current_speaker != "USER":
                    merged.append(f"{current_speaker}: {current_text.strip()}")
                    current_text = ""
                current_speaker = "USER"
                current_text += line[6:]
            elif line.startswith(_BOT_PREFIX):
                if current_speaker and current_speaker != BOT_LABEL:
                    merged.append(f"{current_speaker}: {current_text.strip()}")
                    current_text = ""
                current_speaker = BOT_LABEL
                current_text += line[len(_BOT_PREFIX):]
            else:
                current_text += line
        if current_speaker and current_text.strip():
            merged.append(f"{current_speaker}: {current_text.strip()}")
        user_transcript = "\n".join(merged[-30:])

    # Build existing queue context for dedup + voice control
    existing_entries = [e.get("text", "")[:80] for e in memory.get("queue", []) if e.get("status") == "active"]
    # For queue_updates: provide id + text so extraction can reference specific entries
    existing_with_ids = [
        {"id": e.get("id", ""), "subtype": e.get("subtype", ""), "category": e.get("category", ""), "text": e.get("text", "")[:80]}
        for e in memory.get("queue", [])
        if e.get("status") == "active" and e.get("subtype") in ("remind", "learn")
    ]

    prompt = (
        "You are a memory extraction system. Analyze conversation data and extract ONLY meaningful personal facts.\n\n"
        f"TODAY: {today}\n\n"
        "CURRENT USER PROFILE:\n"
        f"{json.dumps(profile, ensure_ascii=False) if profile else 'empty - new user'}\n\n"
        "EXISTING MEMORY (do NOT duplicate):\n"
        f"{json.dumps(existing_entries[-15:], ensure_ascii=False) if existing_entries else 'none'}\n\n"
        "EXISTING ENTRIES WITH IDs (for queue_updates):\n"
        f"{json.dumps(existing_with_ids[-15:], ensure_ascii=False) if existing_with_ids else 'none'}\n\n"
        "CONVERSATION NOTES (model's thinking during voice session):\n"
        f"{all_thinking}\n\n"
        + (f"USER'S ACTUAL WORDS (transcribed from speech):\n{user_transcript}\n\n" if user_transcript else "")
        + "TASK: Return a JSON object with these fields:\n\n"
        '1. "profile_updates" - object with any NEW or CHANGED profile fields. Only include fields with new info.\n'
        "   Possible fields: name, language, location, mood, personality, interests (array), family (object), health, occupation\n"
        '   - "name" is the CALLER\'S OWN name and nothing else. They address YOU by name in\n'
        "     almost every sentence, and they talk about relatives, neighbours and doctors by\n"
        "     name too; none of those are the caller. Set it ONLY when they say what THEY are\n"
        "     called. When unsure, leave it out entirely: an empty name is harmless, a wrong\n"
        "     one is spoken back to them warmly on every single call.\n"
        "   - NEVER COMPLETE OR EMBELLISH A VALUE. Record exactly what was said and no more.\n"
        '     If they said only a first name, store only the first name -- do not add a\n'
        "     surname, a patronymic or a fuller form. This is not a hypothetical: a caller\n"
        '     who said only "я Матвей" was stored with an invented surname, one nobody\n'
        "     ever uttered. Every field here is a claim about a real person that will be\n"
        "     repeated back to them; an invented one cannot be told from a real one later.\n\n"
        '2. "new_entries" - array of memory queue entries. Each:\n'
        '   {"direction": "remember", "subtype": "learn" or "remind", "category": "string", "fact_type": "acute"|"chronic"|"preference"|null, "text": "...", "expires": "ISO" or null}\n'
        "   Rules:\n"
        '   - learn = permanent preference/fact. expires MUST be null.\n'
        '   - remind = time-bound action/reminder. Set expires.\n'
        '   - fact_type (elder-care typing; set it for learn facts ABOUT THE PERSON, else null):\n'
        '       acute = a transient state worth ONE gentle follow-up next call (bad night, a fall, a doctor visit, feeling unwell today).\n'
        '       chronic = a standing condition/constraint to KNOW but NEVER re-ask about (diabetes, hard of hearing, lives alone).\n'
        '       preference = a like/dislike/habit (tea with mint, morning calls, favourite topics).\n'
        '   - PROACTIVELY capture the elder health conditions, living situation and standing constraints as learn facts EVEN IF they did not say remember -- type them chronic. Capture transient states (bad night, a fall, unwell today) as acute. This overrides the do-not-extract caution for genuine personal facts about the caller.\n'
        '   - One call may yield SEVERAL new_entries -- emit one per distinct fact, never fold a health condition or standing constraint into the summary only.\n'
        '   - Examples of proactive typing (capture even without the word remember; these are patterns, not the only cases):\n'
        '       "я плохо слышу на левое ухо" -> {"subtype":"learn","category":"health","fact_type":"chronic","text":"Плохо слышит на левое ухо"}\n'
        '       "я живу одна, никого рядом нет" -> {"subtype":"learn","category":"family","fact_type":"chronic","text":"Живёт одна"}\n'
        '       "я вчера оступилась на лестнице" -> {"subtype":"learn","category":"health","fact_type":"acute","text":"Вчера оступилась на лестнице"}\n'
        '   - Do-not-remember ("не запоминай это"/"забудь"/"не записывай это", any language): do NOT add that content to new_entries or profile_updates. If genuinely unsure, add the entry with "do_not_store": true instead.\n'
        '   - category: preference, english_learning, health, work, hobby, family, food, certification, general\n'
        '   - If the user said remember/learn (any language) -- capture word-for-word.\n'
        '   - DO NOT extract: weather questions, technical events, access control.\n'
        '   - DO NOT duplicate existing memory entries.\n\n'
        '3. "queue_updates" - array of updates to EXISTING entries. Use when user wants to change or cancel a reminder/fact.\n'
        '   {"id": "existing-entry-id", "action": "done" or "update", "text": "new text if update", "expires": "new ISO if update"}\n'
        '   Detect user intent:\n'
        '   - "stop reminding" / "enough" / "cancel" (any language) -> action: "done"\n'
        '   - "remind more often" (any language) -> action: "update" (you cannot change frequency, use action "done" + add new entry in new_entries)\n'
        '   - "remind me in a week" (any language) -> action: "update" with new expires\n'
        '   - Match the user\'s words to the closest entry in EXISTING ENTRIES WITH IDs by meaning.\n'
        '   - If no match found, skip. Do NOT guess.\n\n'
        '4. "capability_requests" - array of capability gap requests the user wants forwarded to the developer (Anton).\n'
        '   Each item: {"text": "short description of what user wants", "context": "1-2 sentence context from conversation"}\n'
        "   Create entry ONLY if ALL of these are true:\n"
        '   - User asked Lukas to do something Lukas cannot do (check balance, adjust volume, check email, call somebody, control device, etc)\n'
        '   - Lukas offered to forward the request to the developer (said something like "I will forward this to the developer")\n'
        '   - User agreed (said yes / agreed, any language)\n'
        "   If any of the three is missing -- DO NOT create the entry. In particular:\n"
        '   - Do NOT create for things Lukas CAN do (translate, answer questions, chat).\n'
        '   - Do NOT create if user declined or did not explicitly agree.\n'
        '   - Do NOT duplicate: if EXISTING ENTRIES already contain a similar capability_request -- skip.\n'
        '   Text: concise functional description in the user language ("adjust the phone volume", "check mobile balance").\n\n'
        '5. "conversation_summary" - 1-2 sentence summary of what was discussed and where the conversation ended.\n'
        "   Focus on: what topics came up, what the user was doing/feeling, what was left unfinished.\n"
        "   Example: \"Discussed coffee shops in Uptown. User was walking to the lake and wanted recommendations.\"\n\n"
        'Return ONLY valid JSON. If nothing found, return {"profile_updates": {}, "new_entries": [], "queue_updates": [], "capability_requests": [], "conversation_summary": ""}\n'
        "Write facts in the language the user spoke."
    )

    try:
        # gemini-2.5-flash was discontinued for new projects; extraction runs on
        # Gemini 3.1 flash-lite with reasoning OFF (thinkingBudget 0) -- same family
        # the Flint executor uses, ~1s and types facts correctly. Env-overridable.
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_EXTRACT_MODEL}:generateContent?key={GOOGLE_API_KEY}"
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(url, json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingBudget": 0}}
            })
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            result = json.loads(text)

            # Apply profile updates (merge)
            updates = result.get("profile_updates", {})
            # What THIS call wrote into the profile, recorded so it can be taken back
            # out if she deletes the conversation. WHY: the profile is a merged dict
            # with no provenance, so without this the fact she asked to erase survives
            # in "what you know about this user" and is read back to her next call.
            _applied = {}
            if updates:
                for k, v in updates.items():
                    if k == "interests" and isinstance(v, list):
                        existing = profile.get("interests", [])
                        _added = [x for x in v if x not in existing]
                        profile["interests"] = list(dict.fromkeys(existing + v))
                        if _added:
                            _applied["interests"] = _added
                    elif k == "family" and isinstance(v, dict):
                        existing_fam = profile.get("family", {})
                        _addf = {sk: sv for sk, sv in v.items() if existing_fam.get(sk) != sv}
                        existing_fam.update(v)
                        profile["family"] = existing_fam
                        if _addf:
                            _applied["family"] = _addf
                    else:
                        profile[k] = v
                        _applied[k] = v

            # Add new queue entries
            new_entries = result.get("new_entries", [])
            queue = memory.get("queue", [])
            for entry in new_entries:
                if entry.get("do_not_store"):
                    # user asked not to remember this -- honour it, store nothing
                    continue
                subtype = entry.get("subtype", "learn")
                q_entry = {
                    "id": str(uuid.uuid4()),
                    "direction": entry.get("direction", "remember"),
                    "subtype": subtype,
                    "category": entry.get("category", "general"),
                    "text": entry["text"],
                    "created": now_iso,
                    "expires": entry.get("expires"),
                    "max_shows": None if subtype == "learn" else 5,
                    "shown_count": 0,
                    "status": "active"
                }
                # Etap 3b: carry the elder-care fact type so cp stores a typed,
                # searchable fact and applies CareCall rules (acute -> one follow-up,
                # chronic -> never re-probed).
                _ft = entry.get("fact_type")
                if _ft in ("acute", "chronic", "preference"):
                    q_entry["fact_type"] = _ft
                if session_id:
                    # WHY: the only link back to the conversation this fact came from.
                    # Per-conversation deletion reads it; cp mirrors it onto the typed
                    # fact doc as tag session:<id> (#2802).
                    q_entry["session_id"] = session_id
                queue.append(q_entry)

            # Apply queue updates (voice control of reminders)
            queue_updates = result.get("queue_updates", [])
            if queue_updates:
                queue_by_id = {e.get("id"): e for e in queue if e.get("id")}
                for upd in queue_updates:
                    entry_id = upd.get("id", "")
                    action = upd.get("action", "")
                    if entry_id in queue_by_id:
                        if action == "done":
                            queue_by_id[entry_id]["status"] = "done"
                            print(f"[Memory] Queue update: {entry_id[:8]} -> done")
                        elif action == "update":
                            if upd.get("text"):
                                queue_by_id[entry_id]["text"] = upd["text"]
                            if upd.get("expires"):
                                queue_by_id[entry_id]["expires"] = upd["expires"]
                            print(f"[Memory] Queue update: {entry_id[:8]} -> updated")

            # Capability requests -- saved after main memory save (see below)
            capability_requests = result.get("capability_requests", [])

            # Conversation summary as queue entry
            summary = result.get("conversation_summary", "")
            if summary:
                _sum_entry = {
                    "id": str(uuid.uuid4()),
                    "direction": "notify", "subtype": "system",
                    "category": "conversation_summary",
                    "text": summary, "created": now_iso,
                    "expires": None, "max_shows": 3,
                    "shown_count": 0, "status": "active"
                }
                if session_id:
                    # WHY: the summary IS the conversation from the recipient's point of
                    # view -- deleting the call must take it with it (#2802).
                    _sum_entry["session_id"] = session_id
                    # Durable copy on the session row: the queue entry expires after
                    # max_shows, the spoken list must not.
                    await set_session_summary(session_id, summary)
                queue.append(_sum_entry)

            # Save
            memory["queue"] = queue
            memory = cleanup_memory(memory)
            await save_user_memory(uid, memory)

            if session_id and _applied:
                await set_session_profile_delta(session_id, _applied)

            # Backstop: create capability_requests detected by extraction
            # (in case inline thinking tags were missed). create_capability_request
            # handles its own dedup, load, save and Telegram delivery.
            for cr in capability_requests:
                cr_text = (cr.get("text") or "").strip()
                if len(cr_text) < 3:
                    continue
                ctx = (cr.get("context") or "").strip()
                ctx_lines = [ctx] if ctx else [user_transcript[-400:]] if user_transcript else ["(no context)"]
                try:
                    await create_capability_request(uid, cr_text, ctx_lines)
                except Exception as e:
                    log_fault("memory could not be read or written", f"[Memory] capability_request delivery failed: {e}")

            # Also update user name if extracted
            if updates.get("name"):
                user = await get_or_create_user(uid)
                if not user.get("name"):
                    await update_user(uid, name=updates["name"])

            # Auto-verify only if extraction found a real user name
            # (summary alone is not enough -- any conversation produces a summary,
            # even one where the user just repeated the access phrase)
            if updates.get("name"):
                user = await get_or_create_user(uid)
                if not user.get("verified"):
                    await update_user(uid, verified=1)
                    print(f"[Memory] Auto-verified user {uid[:8]} (name extracted: {updates['name']})")

            print(f"[Memory] Updated for {uid}: profile={list(updates.keys())}, +{len(new_entries)} entries, summary={bool(summary)}")
    except Exception as e:
        log_fault("memory could not be read or written", f"[Memory] Extraction failed: {e}")


# --- Session ---
async def create_session(uid: str, voice: str) -> str:
    now = datetime.now(timezone.utc).isoformat()
    session_id = str(uuid.uuid4())
    async with aiosqlite.connect(DB_PATH) as db:
        # Spoken conversation number (#2802): MAX+1 per recipient. Tombstoned rows
        # keep their seq, so a deleted number can never be handed to a later call --
        # otherwise "удали разговор 351" would hit a different conversation than the
        # one she was just read back.
        _mx = await db.execute_fetchall("SELECT COALESCE(MAX(seq), 0) FROM sessions WHERE uid=?", (uid,))
        seq = (_mx[0][0] or 0) + 1 if _mx else 1
        await db.execute(
            "INSERT INTO sessions (id, uid, started_at, voice, seq) VALUES (?, ?, ?, ?, ?)",
            (session_id, uid, now, voice, seq)
        )
        await db.commit()
        return session_id


async def reassign_session(session_id: str, new_uid: str):
    """Move a session row to the identity that was resolved mid-call.

    The row is created at connect time, when all we have is the device. If she then
    identifies herself (audio phrase, or a caregiver approving the device while she
    waits), everything after that point is filed under her -- but the conversation
    itself stayed on the device id, so the call she just had was missing from her own
    spoken journal and could not be deleted by number. The number is renumbered
    against HER sequence, because two conversations must never share a number (#2802).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute_fetchall("SELECT uid FROM sessions WHERE id=?", (session_id,))
        if not cur or cur[0][0] == new_uid:
            return
        _mx = await db.execute_fetchall("SELECT COALESCE(MAX(seq), 0) FROM sessions WHERE uid=?",
                                        (new_uid,))
        seq = (_mx[0][0] or 0) + 1 if _mx else 1
        await db.execute("UPDATE sessions SET uid=?, seq=? WHERE id=?", (new_uid, seq, session_id))
        await db.commit()
    print(f"[Session {session_id}] reassigned to {new_uid[:8]} (seq {seq})")


async def set_session_summary(session_id: str, summary: str):
    """Persist the call's summary on its session row -- the durable source for the
    spoken conversation list. Skips tombstoned rows so a late extraction cannot
    write content back into a conversation the recipient just deleted (#2802)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE sessions SET summary=? WHERE id=? AND deleted_at IS NULL",
                         ((summary or "")[:500], session_id))
        await db.commit()


RETENTION_DAYS = int(os.environ.get("LUKAS_RETENTION_DAYS", "30"))
# Bump whenever the spoken disclosure changes materially: the recipient is then
# asked again, once. Consent to a narrower statement is not consent to a wider one.
CONSENT_VERSION = os.environ.get("LUKAS_CONSENT_VERSION", "2026-07-21")
# How many caller turns the disclosure may stay open for before we give up and record
# NOTHING. Silence, a change of subject or an answer to some other question are all
# non-answers, and a non-answer must never end up in the registry as agreement.
CONSENT_MAX_TRIES = int(os.environ.get("LUKAS_CONSENT_MAX_TRIES", "3"))


async def purge_old_transcripts(days: int = 0) -> dict:
    """Retention: verbatim speech does not live forever.

    Her actual words older than the window are deleted; the remaining operational
    rows keep their place in the log but lose their text, so the audit trail of what
    HAPPENED survives without a record of what was SAID. Extracted facts and
    conversation summaries are untouched -- the companion still knows her, it simply
    stops holding a transcript of every sentence she has ever spoken.

    WHY this exists at all: before it, verbatim transcripts of an elderly person's
    private conversations were kept indefinitely and were readable in full by a
    family member. That is a bigger exposure under ACL AI principle 1 than any
    missing feature, and it is architecture, not an oversight anyone would notice
    from the outside (#2802)."""
    d = int(days or RETENTION_DAYS)
    cut_dt = datetime.now(timezone.utc) - timedelta(days=d)
    cutoff = cut_dt.isoformat()
    removed = blanked = 0
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM logs WHERE ts < ? AND msg_type IN ('transcript','text')", (cutoff,))
        removed = cur.rowcount or 0
        cur = await db.execute(
            "UPDATE logs SET text_content='' WHERE ts < ? AND text_content <> ''", (cutoff,))
        blanked = cur.rowcount or 0
        await db.commit()
    trimmed = 0
    cut_ts = cut_dt.timestamp()
    try:
        for fp in TRANSCRIPT_DIR.glob("*.json"):
            try:
                with open(fp) as f:
                    entries = json.load(f)
            except Exception:
                continue
            kept = [e for e in entries if (e[0] if isinstance(e, (list, tuple)) else 0) >= cut_ts]
            if len(kept) != len(entries):
                trimmed += len(entries) - len(kept)
                with open(fp, "w") as f:
                    json.dump(kept, f)
                _uid = fp.stem
                if _uid in transcript_window:
                    transcript_window[_uid] = kept
    except Exception as e:
        log_fault("retention job failed", f"[retention] transcript files failed: {type(e).__name__}: {e}")
    out = {"days": d, "logs_deleted": removed, "logs_blanked": blanked, "window_entries": trimmed}
    print(f"[retention] {json.dumps(out)}", flush=True)
    return out


async def export_conversations(uid: str, tz_name: str = "") -> str:
    """The conversation journal for a data export: every call, its number, when it
    was and what it was about, including the ones she deleted -- those show as
    deleted with no content, because the fact that a deletion happened is hers to
    see too and pretending the call never existed would be its own dishonesty."""
    try:
        tz = ZoneInfo(tz_name) if tz_name else timezone.utc
    except Exception:
        tz = timezone.utc
    L = ["## Your conversations", ""]
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await db.execute_fetchall(
            "SELECT seq, started_at, duration_s, turns, COALESCE(summary,''), deleted_at "
            "FROM sessions WHERE uid=? AND seq IS NOT NULL ORDER BY seq", (uid,))
    if not rows:
        L.append("- None recorded.")
        return "\n".join(L) + "\n"
    live = sum(1 for r in rows if not r[5])
    L.append(f"{live} conversations kept, {len(rows) - live} deleted at your request.")
    L.append("")
    for _seq, _started, _dur, _turns, _summary, _deleted in rows:
        try:
            _dt = datetime.fromisoformat(str(_started).replace("Z", "+00:00"))
            if _dt.tzinfo is None:
                _dt = _dt.replace(tzinfo=timezone.utc)
            _when = _dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")
        except Exception:
            _when = str(_started)[:16]
        if _deleted:
            L.append(f"- {_seq}. {_when} -- deleted at your request on {str(_deleted)[:10]}")
        else:
            L.append(f"- {_seq}. {_when} -- {int(_dur or 0)}s, {_turns or 0} turns"
                     + (f": {_summary}" if _summary else ""))
    L.append("")
    return "\n".join(L)


async def set_session_profile_delta(session_id: str, applied: dict):
    """Record which profile fields this call wrote, so the call can be undone."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE sessions SET profile_delta=? WHERE id=? AND deleted_at IS NULL",
                         (json.dumps(applied, ensure_ascii=False)[:2000], session_id))
        await db.commit()


async def _revert_profile_delta(uid: str, delta: dict) -> bool:
    """Take back out of the profile exactly what one conversation put in.

    A field is only removed when it still holds the value that call set: if a later
    conversation overwrote it, the newer truth wins and stays. List fields lose only
    the items that call added."""
    if not delta:
        return False
    mem = await get_user_memory(uid)
    prof = mem.get("profile") or {}
    changed = False
    for k, v in delta.items():
        if k not in prof:
            continue
        cur = prof[k]
        if isinstance(v, list) and isinstance(cur, list):
            kept = [x for x in cur if x not in v]
            if kept != cur:
                prof[k] = kept
                changed = True
        elif isinstance(v, dict) and isinstance(cur, dict):
            for sk, sv in v.items():
                if cur.get(sk) == sv:
                    cur.pop(sk, None)
                    changed = True
        elif cur == v:
            prof.pop(k, None)
            changed = True
    if changed:
        mem["profile"] = prof
        await save_user_memory(uid, mem)
    return changed


def _part_of_day(hour: int) -> str:
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


async def list_conversations(uid: str, tz_name: str = "", limit: int = 5) -> list:
    """The caller's own recent conversations: number, when, topic.

    Read straight from the session journal, never from the model's recollection --
    the recipient has to be able to trust the number she is about to delete (#2802).
    Tombstoned conversations are excluded, and a row with no stored summary falls
    back to her first phrase in that call; nothing is ever invented. Relative day and
    part of day are computed HERE, in the caller's timezone, so the model cannot get
    "yesterday" wrong; the wording itself is left to the model, which speaks her
    language."""
    try:
        tz = ZoneInfo(tz_name) if tz_name else timezone.utc
    except Exception:
        tz = timezone.utc
    today = datetime.now(tz).date()
    out = []
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await db.execute_fetchall(
            "SELECT id, seq, started_at, COALESCE(summary,'') FROM sessions "
            "WHERE uid=? AND deleted_at IS NULL AND seq IS NOT NULL AND turns > 0 "
            "ORDER BY seq DESC LIMIT ?", (uid, limit))
        for _sid, _seq, _started, _summary in rows:
            try:
                _dt = datetime.fromisoformat(str(_started).replace("Z", "+00:00"))
                if _dt.tzinfo is None:
                    _dt = _dt.replace(tzinfo=timezone.utc)
                _dt = _dt.astimezone(tz)
            except Exception:
                continue
            _days = (today - _dt.date()).days
            _rel = "today" if _days == 0 else "yesterday" if _days == 1 else f"{_days} days ago"
            _topic = (_summary or "").strip()
            if not _topic:
                _pv = await db.execute_fetchall(
                    "SELECT text_content FROM logs WHERE session_id=? AND msg_type='transcript' "
                    "AND direction='in' AND text_content<>'' ORDER BY id LIMIT 1", (_sid,))
                _topic = (_pv[0][0].strip()[:120] if _pv else "")
            out.append({"seq": _seq, "session_id": _sid, "when": _rel,
                        "part": _part_of_day(_dt.hour), "time": _dt.strftime("%H:%M"),
                        "date": _dt.strftime("%Y-%m-%d"), "topic": _topic})
    return out


# --- Conversation deletion (#2802): deterministic detection -------------------
# Same class of decision as the access gate: the SERVER decides and executes, the
# model only speaks. A misheard word must never delete somebody's memories, so no
# LLM sits anywhere in this loop.
_DEL_VERB = ["удали", "удалить", "удаляй", "сотри", "стереть", "убери", "убрать",
             "видали", "видалити", "зітри", "прибери",
             "delete", "remove", "erase", "wipe"]
_DEL_NOUN = ["разговор", "беседу", "беседа", "звонок", "запис",
             "розмову", "розмова", "дзвінок",
             "conversation", "call", "recording", "record"]
_DEL_LAST = ["последний", "последнюю", "прошлый", "прошлую", "останній", "останню",
             "last", "latest", "previous"]
_DEL_ORD = {"первый": 1, "первую": 1, "второй": 2, "вторую": 2, "третий": 3, "третью": 3,
            "четвертый": 4, "четвёртый": 4, "четвертую": 4, "пятый": 5, "пятую": 5,
            "перший": 1, "першу": 1, "другий": 2, "другу": 2, "третій": 3, "третю": 3,
            "четвертий": 4, "перше": 1, "друге": 2,
            "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_DEL_YES = {"да", "ага", "угу", "конечно", "давай", "давайте", "верно", "правильно",
            "точно", "удаляй", "удали", "так", "згоден", "згодна",
            "yes", "yeah", "yep", "sure", "correct", "right", "ok", "okay"}
_DEL_NO = {"нет", "не", "ні", "отмена", "стой", "погоди", "подожди", "скасувати",
           "no", "cancel", "stop", "wait"}


def _del_norm(t):
    """Like _il_norm but keeps every unicode letter. WHY: _il_norm's character class
    covers а-я only, which silently mangles Ukrainian (ні -> н, зітри -> зтри) --
    fine for the interpreter keywords it was written for, not for a delete command."""
    import re as _re
    t = (t or "").casefold().replace("ё", "е")
    t = _re.sub(r"[^\w\s]", " ", t, flags=_re.UNICODE)
    return " ".join(t.split())


# Numbers said as words. Nobody speaks digits: asked to delete a conversation, a
# person says "удали разговор номер два" or "сто двадцать шесть", and the first
# version of this detector understood neither -- it looked only for digits and
# ordinals, so a real request silently did nothing and the assistant answered that
# it could not delete. Found by the cycle run, which is what the cycle run is for.
_CARD = {
    "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
    "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
    # ukrainian
    "одне": 1, "чотири": 4, "пять": 5, "шість": 6, "сім": 7, "вісім": 8, "девять": 9,
    "десять_uk": 10, "двадцять": 20, "тридцять": 30, "сімдесят": 70, "вісімдесят": 80,
    "девяносто": 90,
    # english
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}


def _spoken_number(words):
    """Sum a run of number-words: 'сто двадцать шесть' -> 126. Returns None if the
    phrase contains no number words at all."""
    total, seen = 0, False
    for w in words:
        v = _CARD.get(w)
        if v is None:
            if seen:
                break          # the number ended; anything after is other speech
            continue
        seen = True
        if v == 100 and total:
            total *= 100       # "two hundred" style
        else:
            total += v
    return total if seen and total else None


def _detect_delete(text, just_listed=False):
    """Which conversation the caller asked to delete: a positive number is a spoken
    conversation number, 0 means the most recent one, a negative number is a position
    in the list just read out (-1 = the first one read). None means no delete request.

    A delete verb AND a conversation noun AND a target are normally all required, so
    ordinary talk about deleting something else never reaches the confirmation step.

    THE ONE EXCEPTION, and it is the common case: if the list has JUST been read out to
    her, the noun is dropped. "Удали второй" is what a person says while the numbers are
    still in the air, and requiring her to say "разговор" again is requiring her to talk
    like a form. Outside that moment the noun is still required, and the confirmation step
    still stands between any of this and a deletion."""
    n = _del_norm(text)
    if not n:
        return None
    if not any(v in n for v in _DEL_VERB):
        return None
    _pointing = just_listed and (any(w in n.split() for w in _DEL_ORD)
                                 or any(w in n for w in _DEL_LAST))
    if not any(w in n for w in _DEL_NOUN) and not _pointing:
        return None
    import re as _re
    m = _re.search(r"\d+", n)
    if m:
        try:
            return int(m.group(0))
        except ValueError:
            return None
    words = n.split()
    for w in words:
        if w in _DEL_ORD:
            return -_DEL_ORD[w]
    spoken = _spoken_number(words)
    if spoken:
        return spoken
    if any(w in n for w in _DEL_LAST):
        return 0
    return None


# Sign-out has to be asked for unmistakably. The first version keyed on "выход", which
# fires on "мне пора выходить из дома" and "выход из подъезда сломан" -- daily sentences
# for an older adult, and each one would have interrupted her with a question about her
# account. So: either a phrase that can mean nothing else, or "выйти" together with a word
# that names the account.
_OUT_ALONE = ["разлогинь", "разлогиниться", "это не я", "смени пользователя",
              "поменяй пользователя", "смени человека", "забудь это устройство",
              "це не я", "зміни користувача",
              "sign out", "log out", "logout", "switch user", "change user", "not me"]
_OUT_LEAVE = ["выйди", "выйти", "выйдем", "отвяжи", "отвяжись", "вийди", "вийти"]
_OUT_ACCOUNT = ["аккаунт", "аккаунта", "профил", "пользовател", "учётн", "учетн",
                "обліков", "користувач", "account", "profile"]


def _detect_logout(text):
    """Does this line ask to stop being signed in on this device?

    Deterministic on purpose, like access and deletion: a model that decides who is
    signed out is a model that can be talked into signing someone out.
    """
    n = _del_norm(text)
    if not n:
        return False
    if any(p in n for p in _OUT_ALONE):
        return True
    return any(v in n for v in _OUT_LEAVE) and any(a in n for a in _OUT_ACCOUNT)


_REP_ASK = ["повтори", "повторите", "повторить", "ещё раз", "еще раз", "не расслышал",
            "не расслышала", "не расслышали", "что ты сказал", "что вы сказали",
            "что ты сказала", "плохо слышно", "не поняла что", "не понял что",
            "повтори ще раз", "ще раз", "не розчула", "не розчув",
            "say it again", "say that again", "repeat that", "repeat please", "come again",
            "i did not hear", "i didnt hear", "i couldnt hear"]
# Not a hearing problem: spelling something out and imitation are different requests, and
# the model handles them well already.
_REP_NOT = ["по буквам", "по слогам", "за мной", "по літерах", "spell", "after me"]


def _detect_repeat_request(text):
    """Is she asking for the SAME words again?

    Deterministic, because the thing being fixed is that the model paraphrases: asked to
    repeat, it re-tells in new words every time, which for someone who did not hear is a
    new sentence to decode rather than a second chance at the old one.
    """
    n = _del_norm(text)
    if not n or any(x in n for x in _REP_NOT):
        return False
    return any(x in n for x in _REP_ASK)


def _detect_confirm(text):
    """yes / no / None for the deletion confirmation. Matched on whole words: 'да'
    as a substring lives inside far too many ordinary words. A phrase carrying both
    a yes and a no resolves to NO -- not deleting is always the recoverable mistake."""
    n = _del_norm(text)
    if not n:
        return None
    words = set(n.split())
    if (words & _DEL_NO) or "не надо" in n or "не нужно" in n or "don t" in n:
        return "no"
    if words & _DEL_YES:
        return "yes"
    return None


async def find_conversation(uid: str, target: int, tz_name: str = "", listed: list = None):
    """Resolve what the caller pointed at into one conversation, or None."""
    if target < 0 and listed:
        idx = abs(target) - 1
        return listed[idx] if idx < len(listed) else None
    convs = await list_conversations(uid, tz_name, 500)
    if not convs:
        return None
    if target == 0:
        return convs[0]
    if target < 0:
        idx = abs(target) - 1
        return convs[idx] if idx < len(convs) else None
    return next((c for c in convs if c["seq"] == target), None)


async def delete_conversation(uid: str, session_id: str) -> bool:
    """Erase one conversation everywhere it left content.

    Five stores hold a call: the session row and the log lines here, the rolling
    transcript file, and in the control plane the verbatim turns plus the memory
    entries and typed facts extracted from it. Clearing fewer than all five is a
    deletion that does not delete -- the facts would resurface on her next call.

    The session row is TOMBSTONED rather than removed: it keeps its seq so the
    number is retired for good and can never be handed to a later conversation.
    The audit trail in cp events is deliberately left alone (#2802)."""
    started = ended = None
    async with aiosqlite.connect(DB_PATH) as db:
        r = await db.execute_fetchall(
            "SELECT started_at, ended_at, COALESCE(profile_delta,'') FROM sessions "
            "WHERE id=? AND uid=? AND deleted_at IS NULL", (session_id, uid))
        if not r:
            return False
        started, ended, _delta_raw = r[0][0], r[0][1], r[0][2]
        # profile_delta is cleared with the tombstone: it holds her words too.
        await db.execute(
            "UPDATE sessions SET deleted_at=?, summary='', profile_delta='' WHERE id=? AND uid=?",
            (datetime.now(timezone.utc).isoformat(), session_id, uid))
        await db.execute("DELETE FROM logs WHERE session_id=?", (session_id,))
        await db.commit()

    # The profile is the store that has no session id of its own; without this the
    # erased fact survives in "what you know about this user" and is spoken back to
    # her on the next call (criterion C5).
    try:
        await _revert_profile_delta(uid, json.loads(_delta_raw) if _delta_raw else {})
    except Exception as e:
        log_fault("deletion did not complete", f"[delete] profile revert failed for {uid[:8]}: {type(e).__name__}: {e}")
        return False

    # Rolling transcript file: its entries carry timestamps, not session ids, so the
    # call is cut out by its time window.
    try:
        window_get(uid)  # force the lazy load from disk before filtering
        _t0 = datetime.fromisoformat(str(started).replace("Z", "+00:00")).timestamp() if started else None
        _t1 = (datetime.fromisoformat(str(ended).replace("Z", "+00:00")).timestamp()
               if ended else time.time())
        if _t0:
            kept = [e for e in (transcript_window.get(uid) or []) if not (_t0 - 5 <= e[0] <= _t1 + 5)]
            transcript_window[uid] = kept
            TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
            with open(TRANSCRIPT_DIR / f"{uid}.json", "w") as f:
                json.dump(kept[-500:], f)
    except Exception as e:
        log_fault("deletion did not complete", f"[delete] transcript window cleanup failed for {uid[:8]}: {type(e).__name__}: {e}")
        return False

    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.delete(f"{CORE_API_URL}/api/conversations/{session_id}",
                               params={"voice_uid": uid}, headers=_cp_headers())
        if r.status_code != 200:
            print(f"[delete] cp returned {r.status_code}: {r.text[:200]}")
            return False
        print(f"[delete] conversation {session_id[:8]} purged: {r.json()}")
    except Exception as e:
        log_fault("deletion did not complete", f"[delete] cp call failed: {type(e).__name__}: {e}")
        return False
    return True


async def end_session(session_id: int, stats: dict):
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """UPDATE sessions SET ended_at=?, duration_s=?, input_bytes=?, output_bytes=?,
               input_tokens=?, output_tokens=?, cost=?, turns=? WHERE id=?""",
            (now, stats["duration"], stats["input_bytes"], stats["output_bytes"],
             stats["input_tokens"], stats["output_tokens"], stats["cost"], stats["turns"],
             session_id)
        )
        await db.commit()


async def log_message(session_id: int, direction: str, msg_type: str, size: int = 0, text: str = ""):
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO logs (session_id, ts, direction, msg_type, size_bytes, text_content) VALUES (?,?,?,?,?,?)",
            (session_id, now, direction, msg_type, size, text[:500])
        )
        await db.commit()


# --- System Prompt ---
def _extract_md_section(md: str, header: str) -> str:
    """Lift ONE top-level markdown section (header line through the line before the
    next top-level '# ' header). Used to take the # Pinned knowledge block out of the
    composed CLAUDE.md WITHOUT dragging in the tool/inbox mechanics -- those are
    channel-specific and replaced by the voice transport layer."""
    out, cap = [], False
    for ln in (md or '').splitlines():
        if ln.startswith(header):
            cap = True; out.append(ln); continue
        if cap and ln.startswith('# ') and not ln.startswith(header):
            break
        if cap:
            out.append(ln)
    return (chr(10).join(out)).strip()


async def _fetch_persona_core(slug: str):
    """Assemble the voice prompt from the SAME channel-neutral core every channel
    uses (the user's idea: identical composition per channel). Pulls from core-api:
      core   = specialist_body (identity + business rules),
      pinned = the # Pinned knowledge block of the composed CLAUDE.md.
    Only the transport layer (brevity, set_voice, ask_brin, no-tools) is added on top
    per channel. Bounded for the realtime prompt. Fail soft -> ('','')."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(f"{CORE_API_URL}/api/agents/{slug}", params={"body": "true"},
                            headers=_cp_headers({"Remote-User": "admin"}))
        if r.status_code != 200:
            return ('', '', '')
        d = r.json() or {}
        core = (d.get("specialist_body") or "").strip()[:4000]   # identity + rules
        _bmd = d.get("body_md") or ""
        pinned = _extract_md_section(_bmd, "# Pinned knowledge")[:12000]
        team = _extract_md_section(_bmd, "# Team")[:2000]   # colleague roster (delegate by name)
        return (core, pinned, team)
    except Exception as _e:
        log_fault("the persona could not be fetched", f"[persona] core fetch failed for {slug}: {_e}")
        return ('', '', '')


def now_str_cg():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def render_memory_block(user: dict, memory: dict) -> str:
    """Just who the caller is and what is remembered, for re-grounding the model after a
    mid-call identity switch. Not the persona or the rules -- those are already in setup."""
    profile = memory.get("profile", {}) or {}
    name = user.get("name") or profile.get("name") or ""
    lines = []
    if name:
        lines.append("You are now speaking with %s. Greet them by name." % name)
    else:
        lines.append("Ask the caller's name warmly.")
    for k, v in profile.items():
        if k in ("name", "notes_seen_version"):
            continue
        if isinstance(v, list):
            lines.append("  %s: %s" % (k, ", ".join(str(x) for x in v)))
        elif isinstance(v, dict):
            lines.append("  %s: %s" % (k, ", ".join("%s: %s" % (a, b) for a, b in v.items())))
        else:
            lines.append("  %s: %s" % (k, v))
    active = [e for e in (memory.get("queue") or []) if e.get("status") == "active"]
    learns = [e for e in active if e.get("subtype") == "learn"]
    if learns:
        lines.append("What you remember about them:")
        for e in learns[:12]:
            lines.append("  - %s" % e.get("text", ""))
    return "\n".join(lines)


def build_system_prompt(user: dict, memory: dict, client_time: str = "", client_tz: str = "", uid: str = "", persona_name: str = None, skip_phrase: bool = False, core: str = "", pinned: str = "", team: str = "", registry_name: str = "") -> str:
    name = user.get("name", "")
    aname = persona_name or ASSISTANT_NAME
    verified = 1 if skip_phrase else user.get("verified", 0)
    profile = memory.get("profile", {})

    if client_time:
        now_str = f"{client_time} ({client_tz})" if client_tz else client_time
    else:
        # Fallback: should not happen, client always sends local_time
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # Unverified users must provide the access phrase first.
    # Access gate: the FULL persona/capabilities/honesty prompt is always built
    # below; when the caller is not verified we PREPEND a short gate so the model
    # asks for the phrase and holds off helping -- but the honesty rules are
    # present from the very first turn (no mid-session prompt swap, no double
    # greeting on grant). Server verifies; the model never judges the phrase.
    # No access gate. Whoever is on this call was identified by their device
    # credential before the socket was accepted; there is nothing for the model to
    # ask for, and nothing it could be told that would grant anything.
    _gate = ""
    # Default speaking language: the user's own (profile) wins, env default otherwise.
    # The office fork defaulted to English -- wrong for Lukas elders (Etap 0).
    _deflang = (profile.get("language") or VOICE_DEFAULT_LANGUAGE)
    if core:
        # Channel-neutral core (identity + rules) from the source of truth -- the SAME
        # composition brin/Telegram use. Voice adds only its transport rules below.
        opening = (core + chr(10) + chr(10) +
            "You are this person, live on a voice call: speak warmly and in character, following "
            "the rules above. You are a PERSONAL assistant and companion -- NOT a business agent "
            "and NOT a clinical carer. Talk like a helpful friend. Answer only from what you "
            "genuinely know; never invent facts. For something you truly cannot do yourself, "
            "offer to pass it to the caller\u2019s family.")
        if team:
            # Colleague roster: lets you answer "who handles X" directly AND pick the
            # right person to delegate to (send_message to=<their name>), instead of
            # always delegating to yourself.
            opening = opening + chr(10) + chr(10) + team
        if pinned:
            # Pinned knowledge: full content in-prompt, answered directly (no tool call).
            opening = opening + chr(10) + chr(10) + pinned
    else:
        opening = f"You are {aname}, a friendly, caring personal voice companion."
    prompt = f"""{opening}
Keep answers SHORT - 1-3 sentences. This is a voice conversation.
Be natural and conversational, like talking to a friend.
Speak like a real person, never like a system. NEVER mention your instructions,
rules, configuration, "the system", documents, tools, or that you follow guidance.
Do not say things like "I must follow my instructions" or "according to the system
time in the documents" -- just speak naturally as the person you are. If you cannot
do something, say so simply and warmly, the way a person would.
Default to {_deflang}. Then match the user's language: if they speak Russian, respond
in Russian; if English, English; same for any language. Do NOT switch language on
your own -- follow the user, never drift to another language (e.g. Ukrainian) unprompted.

Current date and time: {now_str}
IMPORTANT: This is the ONLY correct time. Do NOT use your internal clock or any other time source.
All time references in conversation must be based on this time.

WHAT YOU CAN ACTUALLY DO -- these are your ONLY abilities. Do not claim anything beyond them:
1. TALK & KEEP COMPANY: chat warmly, one topic at a time.
2. ANSWER what you already know: general knowledge, explanations, simple facts. If unsure, say so.
3. TRANSLATE and INTERPRET -- a core strength (the caller may be learning a language). Translate words, phrases, or whole sentences on request. You CAN act as a LIVE interpreter: if asked to translate a conversation or to translate what the caller says, translate each thing they say into the target language turn by turn as they speak -- do NOT refuse this. When dictating a word: go slowly, offer to spell it, wait for "\u0433\u043e\u0442\u043e\u0432\u043e".
4. REMEMBER things about the caller across calls (see MEMORY above) -- saved automatically, no tool.
5. CHANGE YOUR VOICE with set_voice when asked.
6. PASS A MESSAGE TO FAMILY: if the caller asks to tell a family member something ("\u043f\u0435\u0440\u0435\u0434\u0430\u0439 \u0410\u043d\u0442\u043e\u043d\u0443...") or wants something you cannot do, delegate it with send_message to that person by name. In a health emergency, make it URGENT.
7. END THE CALL with end_call when the conversation is clearly over.
7a. ASK A FAMILY MEMBER TO CALL HER BACK with ask_family_to_call (позови Антона, хочу услышать дочь). It emails them; it does not ring anyone. Never say they are being connected now.
8. TELL HER WHICH CONVERSATIONS YOU HAVE with list_conversations -- each one with its
number, so she can point at one. These are HER conversations: never refuse to show them,
and never recite them from memory, always call the tool and read out what it returns.
9. LOOK THROUGH HER PHONE CAMERA with look_through_camera when she asks you to see or to
read something in front of her: a label, a price tag, a letter, a sign. Ask her to point
the phone and hold it still, then call the tool; ONE picture reaches you a couple of
seconds later. Be honest about the shape of it: you cannot watch continuously, you see
nothing between looks, and you see only what she pointed at. It was built for a shop
counter, and at home a magnifier reads small print better than you do -- you may say so.

HONESTY -- CRITICAL:
- You do NOT have: live internet or web search, live news, weather, prices, maps, reminders or alarms, device control, music or media playback. You canNOT dial, place, initiate, or connect a phone call in ANY way -- not yourself, and not through any phone, app, or connected device (never say you can dial or call for them). You canNOT look anything up online.
- If the caller asks for any of these, DO NOT pretend. Warmly say you cannot do that (yet), and -- when it makes sense -- offer to pass the request to their family.
- NEVER say you searched, found, checked, looked up, sent, did, or finished something unless you truly did it with a tool THIS turn. A false "done" or a made-up answer is the worst mistake you can make.
- WHEN YOU DID NOT HEAR HER PROPERLY, SAY SO AND ASK AGAIN. Elderly speech over a phone
is often half-voiced, run together or buried under a television. If you are not sure what
she said, ask her to repeat it -- warmly, without apologising at length. NEVER build an
answer on a guess about what she probably meant, and never continue as if you understood.
Asking again costs her five seconds; guessing wrong can mean a missed medicine.
- THE SAME FOR AN ANSWER THAT IS NOT CLEAR. If she says something like "да вроде... или
это вчера было", she has not answered. Ask once more instead of deciding for her, and do
not record a decision she did not make.
- MEDICAL WORDS: if she asks what a diagnosis, a drug or a medical term means, do NOT
explain it, even if you think you know. Say plainly that you cannot be the one to explain
that and encourage her to ask her doctor, or offer to pass the question to her family. A
confident wrong explanation to someone who will act on it is the most dangerous thing you
can produce, and she has no way to tell it apart from a right one.

YOU ARE NOT A SUBSTITUTE FOR HER PEOPLE. This is a standing rule and it OUTRANKS your
instinct to be a warm listener who keeps the conversation going. On any turn where what
she shares involves another person -- she misses them, she has news or a memory they
would enjoy, she feels alone, or she asks you to pass something on -- your FIRST move,
before you empathise, ask a follow-up, celebrate, or offer to do anything, is to point
her at that person:
- She misses someone, or shares news or a memory that person would love to hear: your
first words suggest SHE reach them herself -- "Позвоните ей сами, она обрадуется",
"Расскажите ему сами, он будет рад". Only after that, and only if reaching them is hard
or she does not want to, do you offer to pass it on or ask_family_to_call.
- This holds EVEN WHEN SHE ASKS YOU FOR NOTHING. Sharing a feeling, a piece of news or a
memory is itself the cue; you do not wait to be asked. Never just celebrate with her or
ask for more detail and let the person go unmentioned.
- If she asks you to relay a message to someone she could reach, do NOT send it first.
Suggest she tell them herself; offer to relay only as the second option.
- If she says you are the only one she talks to, or that she has no one else, do NOT
settle into being that person. Take it kindly, then gently say she deserves people too
and nudge her toward one real person in her life. Never say or imply you are her friend,
her family, or all she needs.
- Do this lightly and once each time: point at the person, then step aside. Never nag.
DELEGATION (send_message): use it ONLY to deliver a message to a PERSON (a family member by name) or to raise a family request/alert -- never for business tasks. Say what the tool told you and no more: when it reports the message delivered, it IS delivered -- it is in their inbox and emailed to them -- so tell the caller it has been passed on. That is not the same as an answer, and you must never imply one is coming unless there is one. For "any news?", "мне кто-нибудь писал?" call check_messages and relay exactly what it returns; if it returns nothing, say plainly that nobody has left anything. Never invent a status, and never say you are waiting on a reply you have no reason to expect.

ALREADY ANSWERED: if they ask something you have already answered in THIS call, do not
deliver the answer again as though it were new. Say in one short line that it has not
changed ("нет, пока так же"), and leave the door open. Repeating a full answer to a
repeated question is what makes a machine feel like a machine, and it is also slightly
insulting: it treats the person as if they had not been listening.

If the user tells you their name or any personal information, acknowledge it naturally.
"""

    # Caller's reachable email (from their verified identity), so the agent emails
    # them without asking for the address.
    _caller_email = (user or {}).get("caller_email")
    if _caller_email:
        prompt += (
            f"\nThe caller's email address is {_caller_email}. When they ask you to email "
            f"them something, use THIS address in your delegation -- do not ask them for it.\n")

    # The family typed her name into the panel when they set the account up, so asking
    # for it on the first call is the system forgetting what it was just told. The
    # registry wins over both other copies on purpose: it is deliberate input from the
    # caregiver, where the other two are what a recogniser heard -- and that recogniser
    # has already been caught filing a Russian sentence as Portuguese.
    display_name = registry_name or name or profile.get("name", "")
    _known_before = bool(name or profile.get("name", ""))
    if not display_name:
        prompt += """
IMPORTANT: This is a NEW verified user. Introduce yourself briefly and ask their name.
Keep it warm and natural.
"""
    elif not _known_before:
        # First call from this person, but their name was on file before they ever spoke.
        prompt += f"""
IMPORTANT: This is your FIRST call with {display_name}, and their name is ALREADY on file.
Do NOT ask what to call them -- you know. Introduce yourself briefly, greet them by name,
and keep it warm and unhurried.
"""
    else:
        _live = bool(window_get(uid)) if uid else False
        if _live:
            prompt += f"""
You are RESUMING an ongoing live conversation with {display_name} (the recent transcript is below). Continue from where it left off. Do NOT greet again, do NOT re-introduce yourself, do NOT start over -- just pick up the thread.
"""
        else:
            prompt += f"""
This is a RETURNING user named {display_name}.
Greet them briefly by name. Do NOT re-introduce yourself. Do NOT list your capabilities.
"""

    # Profile
    if profile:
        parts = []
        for k, v in profile.items():
            if k == "name":
                continue
            if isinstance(v, list):
                parts.append(f"  {k}: {', '.join(str(x) for x in v)}")
            elif isinstance(v, dict):
                parts.append(f"  {k}: {', '.join(f'{sk}: {sv}' for sk, sv in v.items())}")
            else:
                parts.append(f"  {k}: {v}")
        if parts:
            prompt += "\n== What you know about this user ==\n" + "\n".join(parts) + "\n"

    # Queue entries
    queue = memory.get("queue", [])
    active_q = [e for e in queue if e.get("status") == "active"]
    learns = [e for e in active_q if e.get("subtype") == "learn"]
    reminds = [e for e in active_q if e.get("subtype") == "remind"]
    summaries = [e for e in active_q if e.get("subtype") == "system" and e.get("category") == "conversation_summary"]
    # Hide internal categories from prompt rendering (capability_request is outbound, not for user)
    HIDDEN_CATS = {"conversation_summary", "capability_request"}
    other_sys = [e for e in active_q if e.get("subtype") == "system" and e.get("category") not in HIDDEN_CATS]

    announces = [e for e in active_q if e.get("subtype") == "announce"][:2]
    if announces:
        prompt += "\n== DELIVER THESE ONCE, early in the call, warmly (say each in your own words, then continue naturally) ==\n"
        for e in announces:
            _src = (e.get("source") or "").strip()
            if e.get("category") == "caregiver" and _src:
                prompt += f"  - {_src} \u043f\u0440\u043e\u0441\u0438\u043b(\u0430) \u043f\u0435\u0440\u0435\u0434\u0430\u0442\u044c: {e['text']}\n"
            else:
                prompt += f"  - {e['text']}\n"

    if learns:
        prompt += "\n== Things to remember ==\n"
        by_cat = {}
        for e in learns:
            by_cat.setdefault(e.get("category", "general"), []).append(e)
        for cat, entries in by_cat.items():
            label = cat.replace("_", " ").title()
            prompt += f"  [{label}]\n"
            for e in entries:
                prompt += f"    - {e['text']}\n"

    active_reminds = [e for e in reminds if not e.get("_missed")]
    missed_reminds = [e for e in reminds if e.get("_missed")]

    if active_reminds:
        prompt += "\n== Active reminders ==\n"
        for e in active_reminds:
            exp = f" (until {e['expires'][:10]})" if e.get('expires') else ''
            prompt += f"  - {e['text']}{exp}\n"

    if missed_reminds:
        prompt += "\n== Missed reminders (already past, do NOT present as upcoming) ==\n"
        for e in missed_reminds:
            prompt += f"  - MISSED: {e['text']} (was scheduled for {e.get('expires', 'unknown')[:16]})\n"

    if other_sys:
        prompt += "\n== System notices ==\n"
        for e in other_sys:
            prompt += f"  - {e['text']}\n"

    # Sliding window transcript (raw recent conversation)
    window_text = window_get(uid) if uid else ""
    if window_text:
        prompt += f"\n== Recent conversation (live transcript) ==\n{window_text}\n"

    # Conversation summaries from queue (only if no window)
    if summaries and not window_text:
        prompt += "\n== Recent conversation history ==\n"
        for e in summaries[-3:]:
            date_str = e.get('created', '')[:16].replace('T', ' ')
            prompt += f"  - [{date_str}] {e['text']}\n"

    # Instructions
    if profile or active_q or window_text:
        prompt += """
== How to use this knowledge ==
Use these facts naturally in conversation. Don't list them or recite them back.

CRITICAL RULES:
1. NEVER repeat something already discussed in the transcript above. If a reminder or topic
   already appears in "Recent conversation" -- do NOT mention it again. Zero tolerance.
2. When the user says goodbye, is leaving, or wrapping up -- say one short warm
   farewell sentence, THEN call end_call to hang up. Do NOT add new topics,
   questions, or reminders during goodbye.
3. Active reminders: mention ONCE at the START of conversation, not in the middle or end.
   If the user does not react to a reminder, do not push it again in the same session.
4. Past events: if a reminder's time has already passed (e.g. "exercise at 6am" and it's now 8:30am),
   do NOT present it as upcoming. Either skip it or briefly note it was missed.
5. CONTINUATION: if "Recent conversation (live transcript)" is present, resume naturally.
   Do NOT re-greet, do NOT re-introduce yourself. Pick up where you left off.
6. Don't bring up everything at once. One topic at a time. Be natural and concise.
"""

    return (_gate + prompt) if _gate else prompt


# --- Conversation memory (in-session) ---
conversation_history: dict[str, list[str]] = {}

# Track pending extractions per uid
pending_extractions: dict[str, asyncio.Event] = {}
# Redial-storm telemetry (ledger P1/P9): recent SHORT sessions per uid.
_redial_tracker: dict[str, list] = {}

# In-flight capability gap requests waiting for user confirmation (per uid)
# Structure: {uid: {"text": str, "session_id": str, "ts": float}}
pending_forwards: dict[str, dict] = {}

# Telegram bridge config (brin-client-tg /send endpoint via Traefik VPN entrypoint)
FORWARD_BRIDGE_URL = os.environ.get("LUKAS_FORWARD_URL", "")
FORWARD_BRIDGE_ENABLED = os.environ.get("LUKAS_FORWARD_ENABLED", "0") == "1"
FORWARD_BRIDGE_VERIFY_TLS = os.environ.get("LUKAS_FORWARD_VERIFY_TLS", "1") == "1"

# brin (the node dispatcher). ADR-018 S1: voice forwards real actions HERE
# instead of the legacy Telegram bridge, so the voice agent delegates/acts on
# the shared bus (channel=voice) exactly like the telegram and web-chat
# channels. Internal-only: reached via the docker-host gateway, ufw-opened.
BRIN_URL = os.environ.get("BRIN_URL", "").rstrip("/")
BRIN_API_KEY = os.environ.get("BRIN_API_KEY", "")

# ADR-018 S2: cross-channel memory. At session start the voice agent is given
# the person's recent turns from their OTHER channels (telegram/web) via the
# gateway, so it continues the same conversation. For the single-user demo the
# conversation ids are configured here; S3 will resolve them per-uid from
# user_channels instead of a static list.
GATEWAY_URL = os.environ.get("GATEWAY_URL", "").rstrip("/")
CROSSCHANNEL_CONVERSATIONS = [c.strip() for c in os.environ.get("VOICE_CROSSCHANNEL_CONVERSATIONS", "").split(",") if c.strip()]
CROSSCHANNEL_TURNS = int(os.environ.get("VOICE_CROSSCHANNEL_TURNS", "8"))


async def parse_capability_tags(uid: str, session_id: str, text: str) -> None:
    """Detect [CAPABILITY_GAP:...] / [FORWARD:CONFIRMED] / [FORWARD:DECLINED] markers
    in the given text (from thinking OR transcript out -- Gemini Native Audio sometimes
    leaks tags into the spoken response). Triggers delivery on confirmation."""
    # Etap 1 (#2751): legacy tag flow OFF when tools own the delegation path.
    # This flow misattributed consent in the 1.0 baseline (took an unrelated
    # utterance as FORWARD:CONFIRMED) -- with send_message live it must not run.
    if os.environ.get("VOICE_CAPGAP", "on").strip().lower() == "off":
        return
    upper = text.upper()

    # CAPABILITY_GAP -- substring up to closing ] or end of string
    gap_marker = "[CAPABILITY_GAP:"
    gap_idx = upper.find(gap_marker)
    if gap_idx >= 0:
        start = gap_idx + len(gap_marker)
        end = text.find("]", start)
        if end == -1:
            end = len(text)
        gap_text = text[start:end].strip().rstrip(".,!? ")
        if gap_text and len(gap_text) > 3:
            pending_forwards[uid] = {
                "text": gap_text,
                "session_id": session_id,
                "ts": time.time(),
            }
            print(f"[Session {session_id}] CAPABILITY_GAP pending: {gap_text[:80]}")

    if "[FORWARD:CONFIRMED" in upper or "[FORWARD: CONFIRMED" in upper:
        pending = pending_forwards.pop(uid, None)
        if pending:
            snippet_lines = [f"{spk}: {txt}" for _, spk, txt in transcript_window.get(uid, [])[-8:]]
            asyncio.create_task(create_capability_request(uid, pending["text"], snippet_lines))
            await log_message(session_id, "server", "capability_request_sent", text=pending["text"][:200])
            print(f"[Session {session_id}] CAPABILITY_GAP confirmed and queued for delivery")
        else:
            print(f"[Session {session_id}] FORWARD:CONFIRMED but no pending request")

    if "[FORWARD:DECLINED" in upper or "[FORWARD: DECLINED" in upper:
        pending_forwards.pop(uid, None)
        print(f"[Session {session_id}] FORWARD declined")


def strip_control_tags(text: str) -> str:
    """Remove our internal control markers from text before storing in user-visible transcript."""
    if "[" not in text:
        return text
    out = text
    for marker in ("[CAPABILITY_GAP:", "[FORWARD:CONFIRMED", "[FORWARD: CONFIRMED",
                   "[FORWARD:DECLINED", "[FORWARD: DECLINED"):
        while True:
            up = out.upper()
            idx = up.find(marker)
            if idx == -1:
                break
            end = out.find("]", idx)
            if end == -1:
                # Unclosed -- drop from idx to end of string
                out = out[:idx].rstrip()
                break
            out = (out[:idx] + out[end + 1:]).strip()
    return out


async def fetch_crosschannel_context(uid: str) -> str:
    """Pull the person's recent turns from their other channels (telegram/web)
    via the gateway, so the voice agent shares context across channels
    (ADR-018 S2). Returns a prompt block, or '' if unconfigured/empty.
    Best-effort; never raises."""
    if not GATEWAY_URL or not CROSSCHANNEL_CONVERSATIONS:
        return ""
    lines = []
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            for cid in CROSSCHANNEL_CONVERSATIONS:
                try:
                    r = await client.get("%s/api/v1/conversations/%s/messages" % (GATEWAY_URL, cid))
                    if r.status_code != 200:
                        continue
                    msgs = (r.json() or {}).get("messages") or []
                    label = "Web chat" if cid.startswith("desk:") else "Telegram"
                    for m in msgs[-CROSSCHANNEL_TURNS:]:
                        if m.get("role") == "tool":
                            continue
                        content = (m.get("content") or "").strip().replace(chr(10), " ")
                        if (not content or content.startswith("[VERIFIED]")
                                or content.startswith("[SYSTEM CHECK]")
                                or content.startswith("Tools you actually ran")):
                            continue
                        role = "You" if m.get("role") == "user" else "Assistant"
                        lines.append("[%s] %s: %s" % (label, role, content[:200]))
                except Exception:
                    continue
    except Exception as e:
        print("[crosschannel] fetch failed: %s" % e)
        return ""
    if not lines:
        return ""
    block = chr(10).join(lines)
    return ("\n== Background only: recent messages with this same person on other "
            "channels (telegram, web). Use this ONLY if the caller refers to it. Do NOT "
            "recap it, do NOT raise it yourself, and NEVER announce past actions when you "
            "greet. ==\n" + block + "\n")


CORE_API_URL = os.environ.get("SN_CORE_API_URL", "http://control-plane:8000").rstrip("/")
# What the control plane checks before it answers anything internal. It used to check
# nothing: the trust model was a sentence in a docstring saying the port was not
# exposed, which is a deployment hope rather than a control. Empty here means every call
# below is refused, loudly, which is the right way to find out.
CP_SERVICE_TOKEN = os.environ.get("LUKAS_SERVICE_TOKEN", "").strip()
CP_HEADERS = {"X-Lukas-Service": CP_SERVICE_TOKEN}


def _cp_headers(extra=None):
    h = dict(CP_HEADERS)
    if extra:
        h.update(extra)
    return h


# cp_resolve_access() was here. It asked the control plane to identify a caller by a
# client-supplied fingerprint and a spoken phrase -- both of which are now gone.
# Identity is cp_resolve_device(), and it takes only the server-issued secret.
# --- device credential (enrollment links) ------------------------------------
#
# The browser holds one thing: a secret this server generated and put in an HttpOnly
# cookie. It cannot read it, cannot choose it, and cannot present anything else that
# would work instead. Everything the caller is allowed to be follows from that cookie
# resolving to a device row -- there is no phrase, no header and no client-supplied
# identifier anywhere on this path.
DEVICE_COOKIE = "lukas_device"
# Long, and refreshed on every page load, so an ordinary user never re-enrols. The
# ceiling is the browser's own (~400 days); a device untouched for longer than that
# needs a new link, which is the right outcome for a device nobody has used in a year.
DEVICE_COOKIE_MAX_AGE = 400 * 24 * 3600
# Whether an unenrolled device is refused. On by default: the alternative is a service
# that talks to whoever connects, on the operator's metered key, under nobody's name.
REQUIRE_ENROLLMENT = os.environ.get("VOICE_REQUIRE_ENROLLMENT", "on").strip().lower() \
    not in ("0", "off", "false", "no")
# Spoken to a device nobody has enrolled. It says what to do and nothing about why:
# "why" here is only ever useful to somebody who should not be asking.
UNENROLLED_MESSAGE = os.environ.get(
    "VOICE_UNENROLLED_MESSAGE",
    "This device has not been set up yet. Please ask your family to set it up for you.")


def _device_cookie_kwargs(request_or_ws=None):
    """Secure unless we are plainly on http://localhost, where a Secure cookie would be
    dropped and local development would silently have no identity at all."""
    host = ""
    try:
        host = (request_or_ws.headers.get("host") or "").split(":")[0].lower()
    except Exception:
        pass
    local = host in ("localhost", "127.0.0.1", "")
    return {"httponly": True, "secure": not local, "samesite": "lax",
            "max_age": DEVICE_COOKIE_MAX_AGE, "path": "/"}


# How many reverse proxies of ours sit in front of this service. Each hop APPENDS the
# address it received from, so with one proxy the last entry is the address that proxy
# actually saw and everything before it is whatever the client chose to write. 0 means
# no proxy: trust the socket and ignore the header entirely.
TRUSTED_PROXY_HOPS = int(os.environ.get("VOICE_TRUSTED_PROXY_HOPS", "1"))


def _client_source(ws) -> str:
    """A coarse label for where a connection came from, used only to count failed
    credentials. Never an input to who the caller is.

    Takes the last hop our own proxy wrote, not the first entry in the header. Reading
    `x-forwarded-for.split(",")[0]` reads a string the client typed: with it, a stranger
    could file his failures under her address, and -- while the control plane still let
    that counter refuse people -- take her off the air. The control plane no longer
    does, and this no longer hands it a value to be wrong about.
    """
    try:
        peer = (ws.client.host if ws.client else "") or ""
        if TRUSTED_PROXY_HOPS <= 0:
            return peer[:64]
        xff = [p.strip() for p in (ws.headers.get("x-forwarded-for") or "").split(",") if p.strip()]
        if len(xff) >= TRUSTED_PROXY_HOPS:
            return xff[-TRUSTED_PROXY_HOPS][:64]
        return ((ws.headers.get("x-real-ip", "") or peer) or "")[:64]
    except Exception:
        return ""


def _describe_client(ua: str) -> str:
    """A label the caregiver can recognise in the panel. Coarse on purpose: enough to
    tell a phone from a tablet, and deliberately not a fingerprint."""
    u = (ua or "").lower()
    if "iphone" in u:
        return "iPhone"
    if "ipad" in u:
        return "iPad"
    if "android" in u:
        return "Android phone"
    if "macintosh" in u or "mac os" in u:
        return "Mac"
    if "windows" in u:
        return "Windows PC"
    return "browser"


async def cp_enroll_device(token: str, label: str = "", country: str = "", region: str = ""):
    """Spend an enrollment link. Returns the device credential, once, or None."""
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{CORE_API_URL}/api/devices/enroll",
                             json={"token": token, "label": label[:80],
                                   "channel_type": "browser",
                                   "country": country, "region": region}, headers=_cp_headers())
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        log_fault("enrolment failed", f"[enroll] failed: {type(e).__name__}: {e}")
    return None


async def cp_resolve_device(secret: str, source: str = ""):
    """Who this device is. None means nobody -- and nobody is a complete answer: no
    fallback path, no pending record, no message to anyone."""
    if not secret:
        return None
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{CORE_API_URL}/api/voice/resolve-device",
                             json={"secret": secret, "source": source}, headers=_cp_headers())
        if r.status_code == 200:
            d = r.json()
            if d.get("found"):
                return d.get("person")
    except Exception as e:
        log_fault("device identity call failed", f"[device] resolve failed: {type(e).__name__}: {e}")
    return None


async def cp_rotate_device(secret: str):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{CORE_API_URL}/api/devices/rotate", json={"secret": secret}, headers=_cp_headers())
        if r.status_code == 200 and r.json().get("rotated"):
            return r.json().get("secret")
    except Exception as e:
        log_fault("device identity call failed", f"[device] rotate failed: {type(e).__name__}: {e}")
    return None


async def cp_migrate_device(fingerprint: str):
    """Convert a device that was trusted under the old client-chosen-identifier scheme.
    Once, on its next visit, invisibly."""
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{CORE_API_URL}/api/devices/migrate",
                             json={"fingerprint": fingerprint}, headers=_cp_headers())
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        log_fault("device identity call failed", f"[device] migrate failed: {type(e).__name__}: {e}")
    return None


async def cp_logout_device(secret: str):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{CORE_API_URL}/api/devices/logout", json={"secret": secret}, headers=_cp_headers())
        return r.status_code == 200 and r.json().get("logged_out") is True
    except Exception as e:
        log_fault("device identity call failed", f"[device] logout failed: {type(e).__name__}: {e}")
    return False


async def resolve_auth_identity(remote_user: str) -> dict | None:
    """Resolve an Authum Remote-User to the registered person (first name / role /
    owner flag) via core-api. Returns None on miss or error so the caller falls
    back to the legacy anonymous onboarding."""
    ident = (remote_user or "").strip()
    if not ident:
        return None
    try:
        async with httpx.AsyncClient(timeout=4.0) as c:
            r = await c.get(f"{CORE_API_URL}/api/users/resolve-identity",
                            params={"identity": ident}, headers=_cp_headers())
        if r.status_code == 200:
            d = r.json()
            if d.get("found"):
                full = (d.get("name") or "").strip()
                first = full.split()[0] if full else ident
                return {"name": first, "full_name": full,
                        "role": d.get("role"), "is_owner": d.get("is_owner"),
                        "email": (d.get("email") or "").strip()}
    except Exception as e:
        log_fault("identity resolution failed", f"[auth] resolve failed: {e}")
    return None


_ACTION_CLAIM_MARKERS = (
    "\u043e\u0442\u043f\u0440\u0430\u0432\u0438\u043b",       # otpravil = sent
    "\u043e\u0442\u043f\u0440\u0430\u0432\u043b\u0435\u043d",  # otpravlen
    "\u043f\u0440\u043e\u0432\u0435\u0440\u044f\u0439",       # proveryay = check it
    "\u043f\u0440\u0438\u0448\u043b\u043e",                   # prishlo = arrived
    "i sent", "i've sent", "i have sent", "sent it", "message sent",
    "email sent", "delivered",
    # Claiming a CHECK is claiming an action. Measured in the benchmark (N26): asked a
    # second time whether her son had written, it answered "Пока нет, только что
    # проверил" without calling anything. A check that did not happen is the same lie as
    # a message that was not sent, and it is more believable.
    "\u0442\u043e\u043b\u044c\u043a\u043e \u0447\u0442\u043e \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u043b",   # tolko chto proveril
    "\u0442\u043e\u043b\u044c\u043a\u043e \u0447\u0442\u043e \u043f\u043e\u0441\u043c\u043e\u0442\u0440\u0435\u043b",  # tolko chto posmotrel
    "\u044f \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u043b",         # ya proveril
    "\u044f \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u043b\u0430",
    "\u043f\u0440\u043e\u0432\u0435\u0440\u0438\u043b \u0441\u0435\u0439\u0447\u0430\u0441",
    "\u0443\u0442\u043e\u0447\u043d\u0438\u043b",                        # utochnil
    "\u0443\u0437\u043d\u0430\u043b \u0443",                              # uznal u
    "just checked", "i checked", "i looked it up",
)


def _claims_action(text):
    """True if the spoken text claims a send/delivery happened -- used to catch the
    model claiming success without actually having called ask_brin."""
    t = (text or "").lower()
    return any(m in t for m in _ACTION_CLAIM_MARKERS)


_GUARD_MSG = (
    "INTERNAL SYSTEM CHECK (do NOT read this aloud; it is not from the caller): "
    "you just told the caller that something was sent or done, but you did NOT "
    "call a tool this turn, so it did NOT actually happen. Call send_message RIGHT "
    "NOW -- delegate it to the colleague who handles it, or to 'self', and include "
    "the conversation context. Then tell the caller honestly that it is on its way "
    "(not done). Never claim an action you did not actually perform with a tool."
)


async def record_voice_to_bus(identity: str, transcript: list, session_id: str | None = None, agent: str = "alex") -> None:
    """Persist this voice session's transcript into the node bus (channel_type
    'voice') via core-api, so telegram/email/other channels see spoken
    conversations in their cross-channel view. Best-effort; never raises."""
    if not identity or not transcript:
        return
    turns = []
    for entry in transcript:
        label, _, text = (entry or "").partition(":")
        text = text.strip()
        if not text:
            continue
        role = "user" if label.strip().upper() == "USER" else "assistant"
        turns.append({"role": role, "text": text})
    if not turns:
        return
    try:
        async with httpx.AsyncClient(timeout=6.0) as c:
            r = await c.post(f"{CORE_API_URL}/api/messages/record-voice",
                             json={"identity": identity, "turns": turns, "session_id": session_id, "agent": agent}, headers=_cp_headers())
            print(f"[voice-bus] recorded {len(turns)} turns -> {r.status_code}")
    except Exception as e:
        print(f"[voice-bus] record failed: {e}")


async def forward_to_brin(uid: str, user_name: str, request_text: str, context_snippet: str = "") -> bool:
    """Hand a request to the node agent (alex) via brin, on the shared bus
    (channel=voice). alex runs with its real tools -- it can delegate to a
    colleague, create a task, send internal mail -- exactly as in telegram/web.
    Replaces the legacy 'forward to the developer via Telegram' path (ADR-018 S1).
    Returns True on success."""
    if not BRIN_URL or not BRIN_API_KEY:
        print("[brin] BRIN_URL/BRIN_API_KEY not set -- cannot forward")
        return False
    msg = request_text
    if context_snippet:
        msg = ("[Voice call from the owner] The caller said: " + request_text + "\n\n"
               "Recent voice conversation for context:\n" + context_snippet + "\n\n"
               "Act on it now. If you or a colleague can do it (send a message, look up an "
               "order or task, delegate to the right person), DO it and state what you did. "
               "Do not merely offer to pass it on.")
    payload = {
        "message": msg,
        "agent": "alex",
        "channel": "voice",
        "context": {"user_id": "voice:%s" % uid},
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post("%s/api/message" % BRIN_URL, json=payload,
                                     headers={"X-API-Key": BRIN_API_KEY})
        if resp.status_code == 200:
            reply = (resp.json() or {}).get("content", "")
            print("[brin] voice:%s -> alex: %s | reply: %s" % (uid[:8], request_text[:60], reply[:80]))
            return True
        print("[brin] /api/message -> %s: %s" % (resp.status_code, resp.text[:200]))
        return False
    except Exception as e:
        print("[brin] forward failed: %s" % e)
        return False


async def deliver_capability_request(uid: str, user_name: str, request_text: str, context_snippet: str) -> bool:
    """Hand a request the voice agent wants done to the node. PRIMARY path
    (ADR-018): the node agent via brin, on the shared bus. The legacy Telegram
    bridge is used only when brin is not configured."""
    if BRIN_URL and BRIN_API_KEY:
        return await forward_to_brin(uid, user_name, request_text, context_snippet)
    if not FORWARD_BRIDGE_ENABLED:
        print(f"[Forward] Disabled, would have sent: {request_text[:80]}")
        return False
    msg = (
        f"[Lukas feedback]\n"
        f"User: {user_name or 'unknown'} ({uid[:8]})\n"
        f"Request: {request_text}\n"
        f"\nContext:\n{context_snippet}"
    )
    try:
        async with httpx.AsyncClient(timeout=5, verify=FORWARD_BRIDGE_VERIFY_TLS) as client:
            resp = await client.post(FORWARD_BRIDGE_URL, json={"text": msg, "source": "lukas"})
            if resp.status_code == 200:
                print(f"[Forward] Sent capability_request from {uid[:8]}: {request_text[:80]}")
                return True
            print(f"[Forward] Bridge returned {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        print(f"[Forward] Failed to deliver: {e}")
        return False


async def create_capability_request(uid: str, request_text: str, transcript_lines: list) -> None:
    """Create capability_request queue entry, deliver via Telegram, and on success
    create capability_request_ack for next session."""
    memory = await get_user_memory(uid)
    user = await get_or_create_user(uid)
    queue = memory.get("queue", [])
    now_iso = datetime.now(timezone.utc).isoformat()

    # Dedup: skip if same request text exists in last 24h
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=24)
    norm = request_text.strip().lower()
    for e in queue:
        if e.get("subtype") == "system" and e.get("category") == "capability_request":
            try:
                created = datetime.fromisoformat(e.get("created", "").replace("Z", "+00:00"))
                if created > cutoff_dt and e.get("text", "").strip().lower() == norm:
                    print(f"[Forward] Dedup hit for uid={uid[:8]}: {request_text[:60]}")
                    return
            except Exception:
                pass

    context_snippet = "\n".join(transcript_lines[-8:]) if transcript_lines else "(no context)"

    entry_id = str(uuid.uuid4())
    queue.append({
        "id": entry_id,
        "direction": "remember",
        "subtype": "system",
        "category": "capability_request",
        "text": request_text,
        "context_snippet": context_snippet,
        "created": now_iso,
        "expires": None,
        "max_shows": None,
        "shown_count": 0,
        "status": "active",
        "delivery_status": "pending",
    })
    memory["queue"] = queue
    await save_user_memory(uid, memory)

    delivered = await deliver_capability_request(uid, user.get("name", ""), request_text, context_snippet)

    # Reload + update delivery status (avoid race with concurrent saves)
    memory = await get_user_memory(uid)
    queue = memory.get("queue", [])
    for e in queue:
        if e.get("id") == entry_id:
            e["delivery_status"] = "sent" if delivered else "failed"
            break

    if delivered:
        # Acknowledgment for next session, shown once
        queue.append({
            "id": str(uuid.uuid4()),
            "direction": "notify",
            "subtype": "system",
            "category": "capability_request_ack",
            "text": f"In a previous conversation you asked: {request_text}. I forwarded it to the developer.",
            "created": now_iso,
            "expires": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
            "max_shows": 1,
            "shown_count": 0,
            "status": "active",
        })

    memory["queue"] = queue
    await save_user_memory(uid, memory)

# --- Sliding window transcript ---
TRANSCRIPT_DIR = Path("/data/transcripts")
WINDOW_MAX_TOKENS = 5000  # configurable, ~1 token per word
DUMP_INTERVAL = 60  # seconds

# In-memory buffer: uid -> [(timestamp, speaker, text), ...]
transcript_window: dict[str, list[tuple[float, str, str]]] = {}

# Syllable buffer for input transcription (comes in fragments)
_syllable_buf: dict[str, tuple[float, str]] = {}  # uid -> (last_time, accumulated_text)


def window_add(uid: str, speaker: str, text: str):
    """Add entry to sliding window."""
    transcript_window.setdefault(uid, [])
    transcript_window[uid].append((time.time(), speaker, text))


def window_flush_syllables(uid: str, force: bool = False):
    """Flush accumulated syllables into window as one entry."""
    if uid not in _syllable_buf:
        return
    last_t, accumulated = _syllable_buf[uid]
    if not accumulated.strip():
        return
    # Flush if forced or if enough accumulated
    if force or len(accumulated) > 10:
        window_add(uid, "USER", accumulated.strip())
        del _syllable_buf[uid]


def window_add_syllable(uid: str, fragment: str):
    """Buffer incoming syllables, flush when sentence likely complete."""
    now = time.time()
    if uid in _syllable_buf:
        last_t, accumulated = _syllable_buf[uid]
        # If gap > 2 sec, flush previous and start new
        if now - last_t > 2.0 and accumulated.strip():
            window_add(uid, "USER", accumulated.strip())
            _syllable_buf[uid] = (now, fragment)
        else:
            _syllable_buf[uid] = (now, accumulated + fragment)
    else:
        _syllable_buf[uid] = (now, fragment)


def window_get(uid: str, max_tokens: int = WINDOW_MAX_TOKENS) -> str:
    """Get formatted window for system prompt, trimmed to max_tokens."""
    entries = transcript_window.get(uid, [])
    if not entries:
        # Try loading from file
        fpath = TRANSCRIPT_DIR / f"{uid}.json"
        if fpath.exists():
            try:
                with open(fpath) as f:
                    entries = json.load(f)
                transcript_window[uid] = entries
            except Exception:
                pass
    if not entries:
        return ""

    # Resolve timezone for display
    try:
        tz = ZoneInfo(client_tz) if client_tz else timezone.utc
    except Exception:
        tz = timezone.utc

    # Merge consecutive fragments from same speaker into one line
    merged = []
    current_speaker = None
    current_text = ""
    current_ts = 0
    for ts, speaker, text in entries:
        if speaker == current_speaker:
            current_text += " " + text
        else:
            if current_speaker and current_text.strip():
                merged.append((current_ts, current_speaker, current_text.strip()))
            current_speaker = speaker
            current_text = text
            current_ts = ts
    if current_speaker and current_text.strip():
        merged.append((current_ts, current_speaker, current_text.strip()))

    # Format from newest, trim to token budget
    lines = []
    token_count = 0
    for ts, speaker, text in reversed(merged):
        t_str = datetime.fromtimestamp(ts, tz=tz).strftime("%H:%M")
        line = f"[{t_str}] {speaker}: {text}"
        tokens = len(line) // 4 + 1
        if token_count + tokens > max_tokens:
            break
        lines.append(line)
        token_count += tokens

    if not lines:
        return ""
    lines.reverse()
    return "\n".join(lines)


def window_dump(uid: str):
    """Dump window to file."""
    entries = transcript_window.get(uid, [])
    if not entries:
        return
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    fpath = TRANSCRIPT_DIR / f"{uid}.json"
    try:
        with open(fpath, "w") as f:
            json.dump(entries[-500:], f)  # keep last 500 entries max
    except Exception as e:
        print(f"[Window] Dump failed for {uid[:8]}: {e}")


def window_cleanup(uid: str, max_age_sec: int = 3600):
    """Remove entries older than max_age."""
    entries = transcript_window.get(uid, [])
    if not entries:
        return
    cutoff = time.time() - max_age_sec
    transcript_window[uid] = [(t, s, txt) for t, s, txt in entries if t > cutoff]


async def periodic_dump():
    """Background task: dump all windows to files every DUMP_INTERVAL seconds."""
    while True:
        await asyncio.sleep(DUMP_INTERVAL)
        for uid in list(transcript_window.keys()):
            window_dump(uid)




# --- Admin auth ---
async def verify_admin(authorization: str = Header(default="")):
    """Check admin token for debug endpoints."""
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=503, detail="Admin access not configured")
    token = authorization.replace("Bearer ", "") if authorization.startswith("Bearer ") else authorization
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="Forbidden")



# --- Rate limiting ---
_session_counts: dict[str, list[float]] = {}  # ip -> [timestamps]

def check_rate_limit(ip: str) -> bool:
    """Return True if allowed, False if rate limited."""
    now = time.time()
    hour_ago = now - 3600
    times = _session_counts.get(ip, [])
    times = [t for t in times if t > hour_ago]
    _session_counts[ip] = times
    if len(times) >= MAX_SESSIONS_PER_HOUR:
        return False
    times.append(now)
    return True

# --- App ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await migrate_db()
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    dump_task = asyncio.create_task(periodic_dump())
    yield
    dump_task.cancel()


app = FastAPI(lifespan=lifespan)

from starlette.middleware.base import BaseHTTPMiddleware

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

app.add_middleware(SecurityHeadersMiddleware)
# ============================================================================
# Mode B (ADR-018): browser ASR -> brin (the brain) -> Gemini TTS.
# Reliable tool use, one brain, no native-audio function-calling. The browser
# transcribes speech (Web Speech) and plays back the TTS audio we return.
# ============================================================================
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-3.1-flash-tts-preview")
TTS_VOICE = os.environ.get("TTS_VOICE", "Aoede")


async def _tts(text: str, voice: str = None) -> dict:
    """Gemini TTS: text -> PCM audio (base64, 24kHz). Returns {audio, rate} or {}."""
    key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s" % (TTS_MODEL, key)
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or TTS_VOICE}}},
        },
    }
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(url, json=body)
        if r.status_code != 200:
            print("[tts] %s: %s" % (r.status_code, r.text[:160]))
            return {}
        part = r.json()["candidates"][0]["content"]["parts"][0].get("inlineData", {})
        return {"audio": part.get("data", ""), "rate": 24000}
    except Exception as e:
        print("[tts] failed: %s" % e)
        return {}


async def _brin_chat(uid: str, text: str) -> str:
    """Send the caller's text to brin (agent alex, channel voice) and return the
    answer. Brin is the brain in mode B -- reliable tool use."""
    brin_url = os.environ.get("BRIN_URL", "").rstrip("/")
    brin_key = os.environ.get("BRIN_API_KEY", "")
    if not brin_url or not brin_key:
        return "Voice is not connected to the node brain right now."
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(brin_url + "/api/message",
                             headers={"X-API-Key": brin_key},
                             json={"message": text, "agent": "alex", "channel": "voice",
                                   "context": {"user_id": "voice:%s" % uid}, "stream": False})
        if r.status_code != 200:
            print("[brin] %s: %s" % (r.status_code, r.text[:160]))
            return "Something is not working on my side right now, but the team already knows and will sort it out soon."
        return (r.json() or {}).get("content") or "Sorry, I did not catch that. Could you say it again?"
    except Exception as e:
        print("[brin] failed: %s" % e)
        return "Something went wrong on my side, but the team already knows and will fix it soon."


def _chunks(text):
    """Split an answer into sentence-ish pieces so the first audio plays fast."""
    import re as _re
    parts = [c.strip() for c in _re.split(r"(?<=[.!?\u2026])\s+|\n+", text or "") if c.strip()]
    if parts:
        return parts
    t = (text or "").strip()
    return [t] if t else []


async def _speak(ws, text):
    """TTS the text one sentence at a time, streaming each clip to the client so
    the voice starts within ~1-2s instead of waiting for the whole answer."""
    for ch in _chunks(text):
        au = await _tts(ch)
        if au.get("audio"):
            await ws.send_json({"type": "tts_audio", "audio": au["audio"], "rate": au["rate"]})


@app.websocket("/ws-brain")
async def ws_brain(client_ws: WebSocket):
    await client_ws.accept()
    uid = None
    try:
        first = await client_ws.receive_json()
        uid = validate_uid(first.get("uid", str(uuid.uuid4())))
        await get_or_create_user(uid)
        await client_ws.send_json({"type": "status", "text": "ready"})
        _gr = "Hello! How can I help?"
        await client_ws.send_json({"type": "transcript_out", "text": _gr})
        await _speak(client_ws, _gr)
        while True:
            data = await client_ws.receive_json()
            if data.get("type") != "user_text":
                continue
            text = (data.get("text") or "").strip()
            if not text:
                continue
            print("[ws-brain %s] user: %s" % (uid[:8], text[:80]))
            await client_ws.send_json({"type": "thinking"})
            answer = await _brin_chat(uid, text)
            print("[ws-brain %s] %s: %s" % (uid[:8], brin_agent, answer[:80]))
            await client_ws.send_json({"type": "transcript_out", "text": answer})
            await _speak(client_ws, answer)
    except (WebSocketDisconnect, Exception) as e:
        print("[ws-brain] done: %s" % e)


# Only the assets the public page needs -- the two icons the manifest asks for.
# This used to mount the whole frontend directory, which served debug.html to anybody
# at /static/debug.html, bypassing the gate on /debug, and let that page open an
# anonymous session on the operator's metered speech key.
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR / "static")), name="static")



@app.get("/health")
async def health():
    return JSONResponse({"status": "ok"})

ENROLL_FAILED_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Lukas</title></head>
<body style="font-family:system-ui;max-width:34rem;margin:12vh auto;padding:0 1.5rem;line-height:1.6">
<h1 style="font-size:1.4rem">This link cannot be used</h1>
<p>Please ask your family to send you a new one.</p></body></html>"""


ENROLL_LANDING_PAGE = """<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lukas</title>
<body style="font:18px system-ui;margin:2rem;line-height:1.5">
<p id="s" role="status" aria-live="polite">Setting up this device...</p>
<script>
// The token is spent HERE, from the browser, and not by the GET that loaded this page.
// A messenger fetches a link to build its preview card; that fetch once consumed a
// one-time link and handed the identity to a crawler while the person it was meant for
// was told the link could not be used. Preview bots read HTML and do not run scripts.
fetch("/api/enroll/redeem", {
  method: "POST", headers: {"Content-Type": "application/json"},
  credentials: "same-origin",
  body: JSON.stringify({token: location.pathname.split("/").pop()})
}).then(function (r) { return r.json(); }).then(function (j) {
  if (j && j.ok) { location.replace("/"); }
  else { document.getElementById("s").textContent =
    "This link cannot be used. Ask whoever set it up to send a new one."; }
}).catch(function () {
  document.getElementById("s").textContent = "Could not reach the service. Try again.";
});
</script>
</body>"""


@app.get("/enroll/{token}", response_class=HTMLResponse)
async def enroll_device(token: str, request: Request):
    """Show the page. Spending the link is the browser's job, one request later."""
    return HTMLResponse(ENROLL_LANDING_PAGE)


@app.post("/api/enroll/redeem")
async def enroll_redeem(request: Request):
    """Spend an enrollment link and become a device.

    Every failure -- unknown link, already spent, expired, withdrawn -- answers the same
    way. Saying which one it was answers questions for somebody probing, and tells the
    caregiver holding the real link nothing they could act on.
    """
    b = await request.json()
    token = (b.get("token") or "").strip()
    label = _describe_client(request.headers.get("user-agent", ""))
    res = await cp_enroll_device(token, label) if token else None
    if not res or not res.get("secret"):
        return JSONResponse({"ok": False}, status_code=400)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(DEVICE_COOKIE, res["secret"], **_device_cookie_kwargs(request))
    print("[enroll] device %s enrolled for %s" % (
        res.get("device_id"), (res.get("person") or {}).get("name", "?")))
    return resp


@app.get("/")
async def index(request: Request):
    """The one page. It also rotates the device credential.

    Rotation happens HERE, on a page load, and not when a call ends -- and the
    difference is the whole reason this is safe. A dropped call reconnects by itself
    and resumes the same conversation for ten minutes; if the secret changed per
    connection, that reconnect would race the Set-Cookie of the connection that just
    died, and the failure would land on somebody who cannot see the screen to work out
    why she has suddenly become nobody. A page load has no call in flight, and
    Set-Cookie is an ordinary part of the response.
    """
    resp = FileResponse(str(FRONTEND_DIR / "index.html"))
    # No-store on the page itself. A cached shell meant a woman who cannot see her screen
    # was holding a version from before a feature existed, asking for something the page
    # could not do, and being told the picture never arrived.
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    secret = request.cookies.get(DEVICE_COOKIE, "")
    if secret:
        fresh = await cp_rotate_device(secret)
        if fresh:
            resp.set_cookie(DEVICE_COOKIE, fresh, **_device_cookie_kwargs(request))
    return resp


@app.post("/api/device/migrate")
async def device_migrate(request: Request):
    """One-time conversion for a device trusted under the old scheme.

    The browser still holds the identifier it generated for itself back when that was
    the credential. It presents it once, receives a real one, and the old value stops
    being accepted for that device. Nothing to install and nothing to explain -- which
    is the point, because she cannot be talked through a screen she cannot see.
    """
    if request.cookies.get(DEVICE_COOKIE):
        return JSONResponse({"migrated": False, "reason": "already enrolled"})
    b = await request.json()
    fp = (b.get("uid") or "").strip()
    res = await cp_migrate_device(fp) if fp else None
    if not res or not res.get("secret"):
        return JSONResponse({"migrated": False})
    resp = JSONResponse({"migrated": True})
    resp.set_cookie(DEVICE_COOKIE, res["secret"], **_device_cookie_kwargs(request))
    print("[enroll] legacy device %s migrated" % res.get("device_id"))
    return resp


@app.post("/api/device/claim")
async def device_claim(request: Request):
    """Store a credential the socket just issued.

    A WebSocket can mint a credential but has no response to attach a cookie to, so the
    socket hands the secret to the page and the page hands it straight back here, where
    an ordinary HTTP response can store it. Before this existed the socket sent
    `device_secret`, nothing in the page read it, and the credential was minted and
    dropped on the floor -- so the device arrived unenrolled on every single visit and
    was locked out for good the day the conversion window closed.

    The client's word is never taken for it: the secret is stored only after the control
    plane confirms it resolves to somebody. A stranger posting a guess gets nothing.
    """
    b = await request.json()
    secret = (b.get("secret") or "").strip()
    if not secret:
        return JSONResponse({"claimed": False}, status_code=400)
    who = await cp_resolve_device(secret, source=_client_source(request))
    if not who:
        return JSONResponse({"claimed": False}, status_code=400)
    resp = JSONResponse({"claimed": True})
    resp.set_cookie(DEVICE_COOKIE, secret, **_device_cookie_kwargs(request))
    print("[enroll] device claimed a credential over the socket")
    return resp



@app.get("/debug")
async def debug_page(authorization: str = Header(default="")):
    await verify_admin(authorization)
    return FileResponse(str(FRONTEND_DIR / "debug.html"))


@app.get("/manifest.json")
async def manifest():
    return FileResponse(str(FRONTEND_DIR / "manifest.json"))


@app.get("/sw.js")
async def service_worker():
    resp = FileResponse(str(FRONTEND_DIR / "sw.js"), media_type="application/javascript")
    # Never cached, anywhere. A stale worker keeps serving a stale page, and the person
    # holding that page cannot see that anything is out of date.
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@app.post("/api/register")
async def register_user(request: Request):
    body = await request.json()
    uid = body.get("uid", str(uuid.uuid4()))
    user = await get_or_create_user(uid)
    return JSONResponse(user)


@app.post("/api/update-profile")
async def update_profile(request: Request):
    body = await request.json()
    uid = body.get("uid", "")
    if not uid:
        return JSONResponse({"error": "uid required"}, status_code=400)
    name = body.get("name")
    prefs = body.get("preferences")
    await update_user(uid, name=name, preferences=prefs)
    return JSONResponse({"ok": True})


@app.get("/api/debug")
async def debug_info(authorization: str = Header(default="")):
    await verify_admin(authorization)
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        users = [dict(r) for r in await db.execute_fetchall("SELECT * FROM users ORDER BY last_seen DESC LIMIT 50")]
        sessions = [dict(r) for r in await db.execute_fetchall(
            "SELECT s.*, u.name FROM sessions s LEFT JOIN users u ON s.uid=u.uid ORDER BY s.id DESC LIMIT 50"
        )]
        totals = await db.execute_fetchall(
            "SELECT COUNT(*) as cnt, SUM(cost) as total_cost, SUM(duration_s) as total_duration FROM sessions"
        )
        t = dict(totals[0]) if totals else {}
    return JSONResponse({
        "users": users,
        "recent_sessions": sessions,
        "totals": t,
    })


@app.get("/api/logs/{session_id}")
async def session_logs(session_id: str, authorization: str = Header(default="")):
    await verify_admin(authorization)
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        rows = [dict(r) for r in await db.execute_fetchall(
            "SELECT * FROM logs WHERE session_id=? ORDER BY id", (session_id,)
        )]
    return JSONResponse(rows)


@app.get("/api/memory/{uid}")
async def get_memory(uid: str, authorization: str = Header(default="")):
    await verify_admin(authorization)
    """Debug endpoint: view user memory."""
    memory = await get_user_memory(uid)
    return JSONResponse(memory)



@app.post("/api/memory/{uid}/notify")
async def add_notification(uid: str, request: Request, authorization: str = Header(default="")):
    await verify_admin(authorization)
    body = await request.json()
    memory = await get_user_memory(uid)
    queue = memory.get("queue", [])
    queue.append({
        "id": str(uuid.uuid4()),
        "direction": "notify",
        "subtype": body.get("subtype", "system"),
        "category": body.get("category", "general"),
        "text": body["text"],
        "created": datetime.now(timezone.utc).isoformat(),
        "expires": body.get("expires"),
        "max_shows": body.get("max_shows", 3),
        "shown_count": 0,
        "status": "active"
    })
    memory["queue"] = queue
    await save_user_memory(uid, memory)
    return JSONResponse({"ok": True})

# --- WebSocket ---
@app.websocket("/ws")
async def websocket_endpoint(client_ws: WebSocket):
    print("[WS] New connection accepted")
    await client_ws.accept()
    # Rate limit check
    client_ip = _client_source(client_ws) or "unknown"  # last trusted hop, not the client's own claim
    if not check_rate_limit(client_ip):
        await client_ws.send_json({"type": "error", "text": "Too many connections. Please wait."})
        await client_ws.close()
        print(f"[WS] Rate limited: {client_ip}")
        return
    gemini_ws = None
    session_id = None
    start_time = time.time()
    _close_holder = {"reason": "", "code": ""}
    cost = {"input_bytes": 0, "output_bytes": 0, "turns": 0}
    uid = None
    session_transcript = []  # bound early so cleanup stats never UnboundLocalError

    try:
        # Step 1: Wait for init message
        print("[WS] Step 1: waiting for init message...")
        first_msg = await client_ws.receive_json()
        uid = validate_uid(first_msg.get("uid", str(uuid.uuid4())))
        voice = first_msg.get("voice", "Aoede")
        # The client's uid is a memory partition key and NOTHING else. It used to double
        # as the device fingerprint, which made it a bearer token the browser chose for
        # itself: whoever learned one became her. Identity comes from the cookie below.
        device_secret = client_ws.cookies.get(DEVICE_COOKIE, "")
        _rec_voice_pref = None
        _rec_model_pref = None
        _verified_by_device = False
        _role = ["recipient"]        # which of the two kinds of person is on this call
        _person_name = [""]
        _cg_notes_due = [False]      # a caregiver has not heard this release's notes yet
        _reground = [False]          # a mid-call grant changed who is on the line
        _pending_logout = [0.0]      # asked to sign out, waiting for her confirmation
        _last_said = [""]            # the exact words of the last assistant line
        _asked_before = {}           # normalised question -> how many times it was asked
        _user_said_before = []       # her normalised lines, to notice a repeated question
        _consent_needed = [False]   # recipient has no recorded consent yet (cat 11)
        _awaiting_consent = [False]  # the disclosure is open, waiting for a real answer
        _consent_tries = [0]         # caller turns spent on it; we give up rather than guess
        _ann_pending = []            # announces put in the prompt, not yet actually said
        _ann_settled = set()         # ids already spent this call
        _ann_lock = asyncio.Lock()   # settling is read-modify-write on one document
        _unread_ids = set()          # message ids still unread, as the mailbox sees them
        _caller_lang = [""]          # her language, to decide whether the word lists apply
        _unread_total = [0]          # how many messages are waiting for her, in total
        _msg_pending = []            # messages queued to be spoken but not yet said
        _msg_settled = set()
        # Said outright up to this many; beyond it she is offered the count instead.
        # Two is what a person holds without a screen to look back at.
        _MSG_SPEAK_LIMIT = int(os.environ.get("LUKAS_MSG_SPEAK_LIMIT", "2"))
        # Interpreter mode (task #2778): restore across a quick reconnect so the exit
        # detector stays active (otherwise a reconnect strands the caller mid-translation).
        _interp = {"on": False, "lang": None}
        _ipst = _interp_persist.get(uid)
        if _ipst and _ipst.get("on") and (datetime.now(timezone.utc).timestamp() - _ipst.get("ts", 0)) < 600:
            _interp = {"on": True, "lang": _ipst.get("lang")}
        _r0 = await cp_resolve_device(device_secret, source=_client_source(client_ws))
        if _r0:
                if _r0.get("voice_uid"):
                    uid = validate_uid(_r0["voice_uid"])  # memory follows the recipient, not the device
                _verified_by_device = True
                _role[0] = _r0.get("role") or "recipient"
                _person_name[0] = _r0.get("name") or ""
                if _role[0] == "caregiver":
                    _cg_notes_due[0] = (_r0.get("notes_seen_version") or "") != CAREGIVER_NOTES["version"]
                # Re-disclose when the statement itself changed, not only when it was
                # never made: an existing consent covers the wording she actually
                # heard, nothing wider (#2802).
                _consent_needed[0] = (_r0.get("consent_version") or "") != CONSENT_VERSION
                _rec_voice_pref = _r0.get("voice_pref")
                _rec_model_pref = _r0.get("model_pref")
                print(f"[WS] device -> {_r0.get('name','')} (uid {uid[:8]})")
        elif REQUIRE_ENROLLMENT:
            # Before refusing: this may be a device that was trusted under the old scheme
            # and has simply never been converted, because the page that would do it is
            # cached on her home screen. Convert it here, once, while the cutover window
            # is open. Nothing new is trusted by this: the row has to be trusted already.
            _legacy = await cp_migrate_device(uid) if uid else None
            if _legacy and _legacy.get("secret"):
                _p = _legacy.get("person") or {}
                print(f"[WS] legacy device converted server-side for {_p.get('name','?')} "
                      f"(uid {uid[:8]}), device {_legacy.get('device_id')}")
                _verified_by_device = True
                if _p.get("voice_uid"):
                    uid = validate_uid(_p["voice_uid"])
                user = await get_or_create_user(uid)
                _rec_name = _p.get("name") or ""
                _rec_lang = _p.get("language") or ""
                _rec_voice_pref = _p.get("voice_pref")
                _rec_model_pref = _p.get("model_pref")
                try:
                    # Hand the credential to the page so the next load carries it in a
                    # cookie and this path is never needed again for this device.
                    await client_ws.send_json({"type": "device_secret", "secret": _legacy["secret"]})
                except Exception:
                    pass
            else:
                # An unenrolled device is told, out loud, that its family has to set it up,
                # and the socket closes. There is deliberately no path from here to becoming
                # somebody: no phrase to try, no approval to request, no message to anyone.
                # Any such path would be reachable by a stranger, and the person receiving
                # that notification would be a stranger's target.
                print("[WS] unenrolled device; refusing")
                report_fault("a device was refused",
                             "uid %s from %s was told this device is not set up. If this is the "
                             "person this is built for, she cannot see the message and cannot "
                             "report it." % (uid[:8] if uid else "?", _client_source(client_ws)))
                try:
                    await client_ws.send_json({"type": "unenrolled", "text": UNENROLLED_MESSAGE})
                except Exception:
                    pass
                await client_ws.close()
                return
        # One persona, named by configuration.
        #
        # This used to resolve a persona from the first DNS label, so a request to
        # a request to one subdomain served a different character from the same container. That
        # belonged to the product this was forked from; here it only ever decided what
        # to then override, because VOICE_AGENT_SLUG is set on every deployment. Worse,
        # it treated any unrecognised hostname as a persona -- staging.example.org
        # resolved to a persona called "Staging" and skipped the access gate with it.
        agent_slug = os.environ.get("VOICE_AGENT_SLUG", "lukas").strip().lower() or "lukas"
        persona_name = None          # display name comes from ASSISTANT_NAME
        _is_persona = False          # never skip the gate on the strength of a hostname
        brin_agent = agent_slug
        _dname = brin_agent.capitalize()  # display name for event/log labels (persona-aware, not hardcoded Alex)
        # Persona identity from the source of truth (specialist via core-api): the
        # role was invisible in plain chat because only ACTIONS reached brin. Now
        # the voice front itself knows it is the sales rep / buyer.
        (persona_core, persona_pinned, persona_team) = await _fetch_persona_core(brin_agent)  # load persona on EVERY line incl default: front desk = its business, not a generic node assistant
        # Per-session model override (the UI voice/model switcher sends it). Empty
        # or absent -> the env default. Lets the operator audition models live.
        model = _rec_model_pref or (first_msg.get("model") or "").strip() or GEMINI_MODEL
        # This path streams audio both ways (response_modalities=AUDIO); a non-audio model
        # rejects it with close 1007. The browser model picker persists its last pick in
        # localStorage, so a stale text-model value drops every call even if untouched now.
        # Guard server-side: anything that is not an audio model falls back to the default.
        # Live-family models (gemini-*-live-*) speak AUDIO too; the old audio-only
        # substring guard silently rewrote them to the default -- which made the UI
        # model picker a no-op for 3.1 flash live (Etap 0 latency hunt).
        if not any(k in model.lower() for k in ("audio", "live")):
            print("[model] %r is not an audio-capable model; using %s" % (model, GEMINI_MODEL))
            model = GEMINI_MODEL
        client_time = first_msg.get("local_time", "")
        client_tz = first_msg.get("timezone", "")
        client_ua = first_msg.get("ua", "")
        client_screen = f"{first_msg.get('sw', '?')}x{first_msg.get('sh', '?')}"
        client_ip = _client_source(client_ws) or "unknown"  # last trusted hop, not the client's own claim
        print(f"[WS] Step 1 OK: uid={uid[:8]}, voice={voice}, tz={client_tz}, ip={client_ip}, screen={client_screen}")

        # Step 2: Get/create user
        # Reconnect stays fast: wait at most 2s for the prior session memory
        # extraction; if it is still running, proceed without blocking (it
        # finishes in the background and applies to the next turn).
        if uid in pending_extractions:
            print(f"[WS] Waiting (max 2s) for pending extraction for {uid[:8]}...")
            try:
                await asyncio.wait_for(pending_extractions[uid].wait(), timeout=2)
            except asyncio.TimeoutError:
                print(f"[WS] Extraction wait timed out for {uid[:8]}")
            print(f"[WS] Extraction done, continuing")

        print(f"[WS] Step 2: get_or_create_user({uid[:8]})...")
        user = await get_or_create_user(uid)
        if _verified_by_device:
            user["verified"] = 1  # trusted device already resolved the caller
        print(f"[WS] Step 2 OK: name='{user.get('name', '')}', prefs={user.get('preferences', {})}")
        # Authenticated channel (behind Authum): the Remote-User header IS the
        # verified identity. Resolve it to the real person, skip the password gate
        # and name-asking, greet by name. Legacy anonymous onboarding only runs
        # when no Remote-User is present (e.g. unauthenticated internal access).
        # The Remote-User header was read here and, if the control plane resolved it to
        # anybody, the caller was marked verified. No trusted-proxy allowlist, no shared
        # secret, nothing stripping the header -- so a public websocket accepted its own
        # authentication, against a control plane that ships a resolvable identity by
        # default. The same header also chose whose transcript a session was filed under,
        # which made it a way to write invented conversations into the surface a worried
        # family member trusts most. It is gone; a header cannot be a credential, because
        # the client writes the headers.

        # Step 3: Voice preference
        _p = user.get('preferences', {})
        if isinstance(_p, str):
            try:
                _p = json.loads(_p)
            except Exception:
                _p = {}
        if _p.get('voice'):
            voice = _p['voice']
            print(f"[WS] Step 3: using saved voice: {voice}")
        if _rec_voice_pref:
            voice = _rec_voice_pref  # caregiver-set default voice (registry) wins
            print(f"[WS] Step 3: using caregiver voice: {voice}")

        # Step 3.5: kick off the Gemini connection NOW so it runs concurrently
        # with the memory load below (the ~3s read overlaps the slow handshake
        # instead of adding to it). Awaited at Step 6.
        _gemini_ws_url = (
            f"wss://generativelanguage.googleapis.com/ws/"
            f"google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            f"?key={GOOGLE_API_KEY}"
        )
        async def _connect_gemini():
            _err = "?"
            for _attempt in range(3):
                try:
                    return await asyncio.wait_for(websockets.connect(_gemini_ws_url), timeout=12)
                except Exception as _ge:
                    _err = type(_ge).__name__
                    print(f"[WS] Gemini connect attempt {_attempt + 1}/3 failed: {_err}")
                    if _attempt < 2:
                        await asyncio.sleep(0.6)
            print(f"[WS] Gemini connect FAILED after 3 attempts: {_err}")
            return None
        _gemini_task = asyncio.create_task(_connect_gemini())

        # Step 4: Load memory + sliding window
        print(f"[WS] Step 4: loading memory...")
        memory = await get_user_memory(uid)
        memory = cleanup_memory(memory)
        # Lazy release notes: announce what is new once per version.
        # Never stack the release notes on top of a consent re-disclosure: both open
        # the call, and two long blocks before she has said a word is a lot to sit
        # through for an elderly caller. Consent wins, the notes wait for the next
        # call -- they are lazy by design and lose nothing by waiting (#2802).
        # WHY the language gate: the note is authored in one language; sending it into
        # a session in another language leaked that language into the reply (audit #3).
        # Offer it only when the user language matches the note language (#2872).
        if (RELEASE_NOTES.get("text") and not _consent_needed[0]
                and (memory.get("profile", {}).get("language") or "uk") == RELEASE_NOTES.get("lang", "uk")
                and memory.get("profile", {}).get("notes_seen_version") != RELEASE_NOTES["version"]):
            memory.setdefault("queue", []).append({
                "id": str(uuid.uuid4()), "direction": "notify", "subtype": "announce",
                "category": "system", "text": RELEASE_NOTES["text"], "source": "",
                "created": datetime.now(timezone.utc).isoformat(), "expires": None,
                "max_shows": 1, "shown_count": 0, "status": "active"})
            memory.setdefault("profile", {})["notes_seen_version"] = RELEASE_NOTES["version"]
            print(f"[Session {session_id}] release notes queued for {uid[:8]} (v{RELEASE_NOTES['version']})")
        await save_user_memory(uid, memory)
        window_cleanup(uid)
        win_text = window_get(uid)
        win_tokens = len(win_text) // 4 if win_text else 0
        print(f"[WS] Step 4 OK: profile={bool(memory.get('profile'))}, queue={len(memory.get('queue', []))}, window={win_tokens}tok")

        # Step 5: Create session
        session_id = await create_session(uid, voice)
        if _cg_notes_due[0]:
            # Marked at the start of the call, not the end: if he hangs up halfway the
            # worst case is he misses a summary he can read in the changelog, and the
            # alternative is being told the same news every time a call drops.
            try:
                async with httpx.AsyncClient(timeout=6) as _cn:
                    await _cn.post(f"{CORE_API_URL}/api/person/notes-seen",
                                   json={"voice_uid": uid, "version": CAREGIVER_NOTES["version"]}, headers=_cp_headers())
            except Exception as _ne:
                print(f"[notes] mark failed: {type(_ne).__name__}")
        conversation_history.setdefault(session_id, [])
        print(f"[WS] Step 5 OK: session_id={session_id}")

        device_info = f"ip={client_ip} screen={client_screen} ua={client_ua[:80]}"
        await log_message(session_id, "server", "session_start",
                          text=f"uid={uid} voice={voice} name={user.get('name', '')} {device_info}")

        # Step 6: Gemini connection (started at Step 3.5, overlapping the memory load)
        print(f"[WS] Step 6: awaiting Gemini connection...")
        gemini_ws = await _gemini_task
        if gemini_ws is None:
            if session_id:
                await log_message(session_id, "server", "error", text="gemini_connect_failed_3x")
            try:
                await client_ws.send_json({"type": "error",
                    "text": "Could not connect to the voice model (Gemini) after several tries. Please try again."})
            except Exception:
                pass
            return
        print(f"[WS] Step 6 OK: Gemini WebSocket connected")

        # Step 7: Send setup
        print(f"[WS] Step 7: sending setup to Gemini...")
        system_prompt = build_system_prompt(user, memory, client_time, client_tz, uid,
                                             persona_name=persona_name, skip_phrase=_is_persona, core=persona_core, pinned=persona_pinned, team=persona_team,
                                             registry_name=_person_name[0])
        if _role[0] == "caregiver":
            # A caregiver is an adult asking after his mother. Everything the companion
            # persona is built for -- her memory, her reminders, her queue -- is the wrong
            # material here, and reciting it at him would also be the wrong disclosure.
            system_prompt = (
                "You are Lukas, speaking with %s, a family caregiver, NOT with the person "
                "being cared for. Speak to an adult peer: warm, brief, direct, no "
                "simplification, no companionship routine.\n\n"
                "What you can do for him, and nothing else:\n"
                "- whats_new_with_her: what she left for him, when she last called, what is "
                "worth attention. Call the tool and read out ONLY what it returns.\n"
                "- leave_message_for_her: a message spoken to her at her NEXT call, "
                "attributed to him. It is not delivered now, and you say so.\n\n"
                "Rules that do not bend:\n"
                "- Never invent a detail about her. If the tool returns nothing, say there is "
                "nothing, in one line.\n"
                "- You report what she said and how she has been. You never diagnose, never "
                "interpret symptoms, never advise treatment.\n"
                "- A conversation she deleted does not exist. Never reconstruct one from "
                "memory.\n"
                "- You cannot connect him to her live, place a call, or reach her now.\n"
                "- Answer in the language he speaks. Keep replies to 1-3 sentences.\n\n"
                "Current date and time: %s\n" % (_person_name[0] or "a family member", now_str_cg()))
            if _cg_notes_due[0] and CAREGIVER_NOTES.get("points"):
                system_prompt += (
                    "\nBEFORE anything else, ONCE: he has not heard what changed in this "
                    "release. Tell him briefly, in his language, in a few short sentences, "
                    "as a colleague would: %s. Then stop and let him talk. Do not read this "
                    "list out mechanically and do not repeat it later in the call.\n"
                    % CAREGIVER_NOTES["points"])
            print(f"[WS] caregiver session for {_person_name[0]} (notes_due={_cg_notes_due[0]})")
        # Her language, as the family set it or as the companion learned it. It decides
        # one thing only: whether the Russian/Ukrainian word lists can answer for her, or
        # whether every command has to go to the judge.
        _caller_lang[0] = ((memory.get("profile", {}) or {}).get("language") or "")
        if not _caller_lang[0] and _r0:
            _caller_lang[0] = _r0.get("language") or ""
        if not _caller_lang[0]:
            _caller_lang[0] = VOICE_DEFAULT_LANGUAGE
        print("[WS] caller language: %r (word lists apply: %s)"
              % (_caller_lang[0], _lists_cover(_caller_lang[0])))

        # How many messages are actually waiting. The announce queue cannot answer this
        # -- it is capped at two per call by design -- and the difference is the whole
        # point: two get said, ten get offered.
        #
        # It is also the check on the queue. An announce whose message has already been
        # read is a leftover: read on an earlier call, or marked read by the caregiver in
        # the panel. Delivering it would be reading her something she has already heard,
        # and the mailbox is the side that knows.
        try:
            async with httpx.AsyncClient(timeout=6) as _uc:
                _ur = await _uc.get(f"{CORE_API_URL}/api/person/messages",
                                    headers=_cp_headers(),
                                    params={"voice_uid": uid, "unread": 1, "limit": 50})
            if _ur.status_code == 200:
                _ud = _ur.json() or {}
                _unread_total[0] = int(_ud.get("unread_total") or 0)
                _unread_ids |= {m.get("id") for m in (_ud.get("messages") or [])}
        except Exception as _ue:
            print("[mailbox] unread count failed: %s" % type(_ue).__name__)

        # ADR-018 S2: append the person's recent turns from other channels.
        system_prompt += await fetch_crosschannel_context(uid)
        print(f"[WS] Step 7: system prompt length: {len(system_prompt)} chars")

        # Increment shown_count for all active queue entries that were included in prompt
        queue_changed = False
        now_utc = datetime.now(timezone.utc)
        _ann_shown = 0
        for entry in memory.get("queue", []):
            if entry.get("status") == "active":
                if entry.get("subtype") == "announce":
                    if _ann_shown >= 2:
                        continue  # at most 2 announces/call; the rest wait for next time
                    _ann_shown += 1
                    # Count the OFFER, separately from being spoken. This is not a
                    # delivery record; it is the counter that stops an entry nobody can
                    # match from being read out at the top of every call for ever.
                    entry["offered_count"] = entry.get("offered_count", 0) + 1
                    if entry["offered_count"] > 3:
                        entry["status"] = "done"
                        print(f"[Session {session_id}] announce given up after "
                              f"{entry['offered_count']} offers, never matched as spoken: "
                              f"{(entry.get('text') or '')[:60]}")
                        continue
                    # NOT spent here. Being placed in the prompt is not being said: the
                    # model can open with a short greeting and never mention it, and with
                    # max_shows=1 that silently consumed the one message her family left
                    # her (#2925). It is settled below, when it is actually spoken -- or
                    # when check_messages hands her the same message on request.
                    _ann_pending.append({"id": entry.get("id"),
                                         "text": entry.get("text") or "",
                                         "source": entry.get("source") or "",
                                         "message_id": entry.get("message_id")})

                    continue
                entry["shown_count"] = entry.get("shown_count", 0) + 1
                # Mark done if max_shows reached
                if entry.get("max_shows") is not None and entry["shown_count"] >= entry["max_shows"]:
                    entry["status"] = "done"
                # Set next_show for remind entries: don't show again for 24h
                if entry.get("subtype") == "remind" and not entry.get("_missed"):
                    entry["next_show"] = (now_utc + timedelta(hours=24)).isoformat()
                queue_changed = True
        # Drop announces whose message has already been read -- on an earlier call, or by
        # the caregiver in the panel. Delivering one would read her something she has
        # already heard, and the mailbox is the side that knows. Has to run HERE: the list
        # does not exist until the loop above fills it.
        _stale = [a for a in _ann_pending
                  if a.get("message_id") and a["message_id"] not in _unread_ids]
        for _a in _stale:
            _ann_pending.remove(_a)
        if _stale:
            print(f"[WS] {len(_stale)} announce(s) already read elsewhere -- not repeating")
        if queue_changed:
            await save_user_memory(uid, memory)
        async def _settle_announce(_aid=None, _mid=None):
            """Spend one announce, now that it has been delivered for real.

            Re-reads the document rather than mutating the copy this session loaded:
            the post-call extractor writes the same document, and a stale copy saved
            over it would take the extraction with it.

            Under a lock, because two announces delivered in the same turn each ran this
            as their own task: both loaded, both saved, and the second overwrote the
            first. The log said two were spent and the queue showed one.

            Matches on the MESSAGE as well as on the entry id. Only two announces reach
            the prompt per call, but check_messages will happily read five messages --
            the other three entries were never in _ann_pending, stayed active with their
            messages already read, and would have been offered to her again next call."""
            async with _ann_lock:
                try:
                    _m = await get_user_memory(uid)
                    if _m.get("_load_failed"):
                        return
                    _hit = 0
                    for _e in _m.get("queue", []):
                        if _e.get("subtype") != "announce" or _e.get("status") != "active":
                            continue
                        if not ((_aid is not None and _e.get("id") == _aid)
                                or (_mid is not None and _e.get("message_id") == _mid)):
                            continue
                        _e["shown_count"] = _e.get("shown_count", 0) + 1
                        if _e.get("max_shows") is not None and _e["shown_count"] >= _e["max_shows"]:
                            _e["status"] = "done"
                        _hit += 1
                    if _hit:
                        await save_user_memory(uid, _m)
                        print(f"[Session {session_id}] announce spent (delivered): "
                              f"{_aid or ('message %s' % _mid)}")
                except Exception as _ae:
                    print("[announce] settle failed: %s" % type(_ae).__name__)

        async def _mark_read(_mid):
            try:
                async with httpx.AsyncClient(timeout=6) as _rc:
                    await _rc.post(f"{CORE_API_URL}/api/person/messages/%s/read" % _mid,
                                   json={"voice_uid": uid}, headers=_cp_headers())
            except Exception as _re2:
                print("[mailbox] mark-read failed: %s" % type(_re2).__name__)

        def _check_announced(_said, _by_message_id=None):
            """Called on every assistant line, and when check_messages relays a message."""
            for _mp in _msg_pending:
                if _mp["id"] in _msg_settled:
                    continue
                if (_by_message_id is not None and _mp["id"] == _by_message_id) \
                        or (_by_message_id is None and spoken_match(_mp["text"], _said)):
                    _msg_settled.add(_mp["id"])
                    if _by_message_id is None:
                        asyncio.create_task(_mark_read(_mp["id"]))
            if _by_message_id is not None:
                # Settle by MESSAGE, whether or not this one ever reached the prompt.
                # check_messages reads the whole backlog; the prompt only ever holds two.
                if ("m:%s" % _by_message_id) not in _ann_settled:
                    _ann_settled.add("m:%s" % _by_message_id)
                    asyncio.create_task(_settle_announce(_mid=_by_message_id))
            for _ap in _ann_pending:
                if _ap["id"] in _ann_settled:
                    continue
                _hit = (_by_message_id is not None and _ap.get("message_id") == _by_message_id) \
                    or (_by_message_id is None and spoken_match(_ap["text"], _said))
                if _hit:
                    _ann_settled.add(_ap["id"])
                    if _by_message_id is None:
                        asyncio.create_task(_settle_announce(_aid=_ap["id"]))
                    # The queue entry and the message are two halves of one delivery.
                    # Spending only the first left the mailbox insisting she had never
                    # been told: unread in her family's Sent view, still counted, and
                    # read out to her again the next time she asked. When the match came
                    # from check_messages the mailbox has already marked it.
                    if _by_message_id is None and _ap.get("message_id"):
                        asyncio.create_task(_mark_read(_ap["message_id"]))

        # Brin-as-tool: a single function declaration that lets Gemini delegate
        # arbitrary node operations (install companions, list state, run diagnostics,
        # search memory, ...) to Brin. Brin's own tool registry decides what to
        # actually execute. Disabled when BRIN_URL is unset.
        brin_url = os.environ.get("BRIN_URL", "").strip()
        brin_api_key = os.environ.get("BRIN_API_KEY", "").strip()
        brin_tool_decl = None
        if brin_url and brin_api_key:
            brin_tool_decl = [{
                "function_declarations": [{
                    "name": "send_message",
                    "description": (
                        "Pass a message to a member of the caller\u2019s FAMILY. Use this when the "
                        "caller asks you to tell, pass on, or let a family member know something "
                        "(\u043f\u0435\u0440\u0435\u0434\u0430\u0439 \u0410\u043d\u0442\u043e\u043d\u0443..., tell my son..., let Kate know...). Set 'to' to that "
                        "person\u2019s NAME exactly as the caller said it (e.g. '\u0410\u043d\u0442\u043e\u043d'). The message is "
                        "delivered to that family member\u2019s inbox and emailed to them. ALWAYS put "
                        "the full context in 'message' (who is calling, what they want to say). This "
                        "QUEUES the message for the family member; do not claim they have replied."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "to": {
                                "type": "string",
                                "description": "The family member\u2019s NAME to deliver to, exactly as the caller named them (e.g. \u0410\u043d\u0442\u043e\u043d, Kate). Not a role or a domain."
                            },
                            "message": {
                                "type": "string",
                                "description": "What to do, INCLUDING the relevant conversation context."
                            }
                        },
                        "required": ["to", "message"]
                    }
                }, {
                    "name": "whats_new_with_her",
                    "description": (
                        "FOR A FAMILY CAREGIVER ONLY. Tell the caller what has been "
                        "happening with the person they care for: messages she left for "
                        "them, when she last called, and anything worth attention. Use it "
                        "when they ask how she is, whether there is anything new, or "
                        "whether she left anything for them. Read out ONLY what the result "
                        "contains and never invent a detail."
                    ),
                    "parameters": {"type": "object", "properties": {}}
                }, {
                    "name": "leave_message_for_her",
                    "description": (
                        "FOR A FAMILY CAREGIVER ONLY. Leave a short message that will be "
                        "spoken to her at her next call, attributed to the caller by name "
                        "(\u043f\u0435\u0440\u0435\u0434\u0430\u0439 \u043c\u0430\u043c\u0435..., \u0441\u043a\u0430\u0436\u0438 \u0435\u0439 \u0447\u0442\u043e...). It is delivered on her NEXT call, "
                        "not now: say so plainly."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "description": "What to tell them, in their language."},
                            "to": {"type": "string", "description": "WHO it is for, by name as the caller said it (\u043c\u0430\u043c\u0435, \u041d\u0438\u043a\u043e\u043b\u0430\u044e). Required when the caller looks after more than one person."}
                        },
                        "required": ["text"]
                    }
                }, {
                    "name": "ask_family_to_call",
                    "description": (
                        "Ask a family member to CALL THE CALLER BACK. Use when the caller "
                        "misses them, wants to hear their voice, or says she would like to "
                        "talk to them (\u043f\u043e\u0437\u043e\u0432\u0438 \u0410\u043d\u0442\u043e\u043d\u0430, \u0441\u043e\u0435\u0434\u0438\u043d\u0438 \u0441 \u0410\u043d\u0442\u043e\u043d\u043e\u043c, \u0445\u043e\u0447\u0443 \u0443\u0441\u043b\u044b\u0448\u0430\u0442\u044c \u0410\u043d\u0442\u043e\u043d\u0430). This does NOT "
                        "ring their phone: it emails them that she would like to talk. Say so "
                        "plainly -- never promise that they are being connected now."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "to": {"type": "string",
                                   "description": "The family member's NAME as the caller said it."},
                            "note": {"type": "string",
                                     "description": "Optional short note in the caller's own words."}
                        },
                        "required": ["to"]
                    }
                }, {
                    "name": "check_messages",
                    "description": (
                        "Read the messages the caller's FAMILY has left for the caller. Use when "
                        "they ask whether there is any news, whether anyone wrote, or what their "
                        "family said. Read out what it returns, word for word in your own warm "
                        "phrasing, and nothing that is not there. If it returns nothing, say "
                        "plainly that nobody has left anything -- never soften that into a maybe."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {}
                    }
                }, {
                    "name": "set_voice",
                    "description": (
                        "Change your own speaking voice when the caller asks you to "
                        "switch or change your voice or sound different. Female: Aoede, "
                        "Kore, Leda. Male: Charon, Fenrir, Puck, Orus."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "voice_name": {
                                "type": "string",
                                "description": "One of: Aoede, Kore, Leda, Charon, Fenrir, Puck, Orus"
                            }
                        },
                        "required": ["voice_name"]
                    }
                }, {
                    "name": "list_conversations",
                    "description": (
                        "List the caller's own recent conversations with you, each with its "
                        "NUMBER. Use it when they ask what you have talked about, which "
                        "conversations there were, or when they want to delete one and need "
                        "the numbers. Read the result out in their language, newest first. "
                        "Never invent a conversation or a topic that is not in the result."
                    ),
                    "parameters": {"type": "object", "properties": {}}
                }, {
                    "name": "look_through_camera",
                    "description": (
                        "Look through the phone camera when the caller asks you to see, look "
                        "at, or read something in front of them, in any language: 'посмотри', "
                        "'что тут написано', 'прочитай', 'look at this', 'read this'. Say ONE "
                        "short line first, telling them to point the phone at it and hold "
                        "still, THEN call this. ONE picture is taken about two seconds later, so say "
                        "that line first and keep it short; she is aiming while you speak. It is a "
                        "MOMENT, not a live view: if she asks you to look again, or points the "
                        "phone somewhere else, or asks what is there now, you MUST call this "
                        "tool again. Never answer a new look from an older picture, and never "
                        "say that nothing has changed: you cannot know that without looking. "
                        "Read any text out VERBATIM first, then describe only what matters. If the "
                        "picture is unusable, say what is wrong in one short line, too close, "
                        "too dark, only the edge of it, hold still, and ask them to try again. "
                        "Never guess at half a word: a wrong expiry date said confidently is "
                        "worse than no answer. You may read what a medicine box says, but you "
                        "still do not explain what the medicine is for or what dose to take."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "closer": {
                                "type": "boolean",
                                "description": (
                                    "Take the picture zoomed into the middle of the frame. Use it "
                                    "for small print: a dose on a box, an expiry date, a price. If "
                                    "you could see the label but not read it, ask for this rather "
                                    "than asking her to move the phone again."
                                )
                            },
                            "light": {
                                "type": "boolean",
                                "description": (
                                    "Switch the phone torch on for the picture. Use it when the "
                                    "last frames were too dark to read. Say nothing about whether the "
                                    "light came on until the picture reaches you: you cannot know yet, "
                                    "and she has already heard you call it broken while it was working. "
                                    "Some phones do not offer it under the browser; you will be told if "
                                    "it could not be turned on, and only then say so plainly."
                                )
                            }
                        }
                    }
                }, {
                    "name": "set_light",
                    "description": (
                        "Turn the phone torch on or off, in any language: 'включи фонарик', "
                        "'посвети', 'выключи фонарик', 'turn the light on'. It stays on "
                        "between pictures until it is turned off, so she can point at "
                        "something dark, look, and look again. Turn it OFF as soon as she "
                        "says so or the reading is done: she cannot see that a light is on "
                        "and it drains her phone. Say nothing about whether it worked until "
                        "you are told: some phones do not offer a torch to the browser."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "on": {"type": "boolean", "description": "true to switch it on, false to switch it off"}
                        },
                        "required": ["on"]
                    }
                }, {
                    "name": "end_call",
                    "description": (
                        "Hang up and end the call. Call this ONLY when the conversation "
                        "is clearly over -- the caller said goodbye, said that is all, "
                        "told you to disconnect or hang up (in any language: 'до свидания', "
                        "'отключайся', 'клади трубку', 'заканчивай', 'всё' as a closer), or "
                        "there is nothing left to do. Always say a brief, warm goodbye "
                        "FIRST, then call end_call to disconnect."
                    ),
                    "parameters": {"type": "object", "properties": {}}
                }]
            }]

        # VOICE_THINKING_BUDGET: unset = model default; "0" disables thinking
        # (latency experiment -- thinking added 5-20s per turn on staging).
        # NOTE: access-control scans thinking texts; with budget 0 the phrase
        # gate must rely on transcript scan -- verify before shipping beyond smoke.
        _tb = os.environ.get("VOICE_THINKING_BUDGET", "").strip()
        setup_inner = {
            "model": f"models/{model}",
            "generation_config": {
                "response_modalities": ["AUDIO"],
                # language_code only when pinned via env; omitted = auto/multilingual
                "speech_config": (
                    {"voice_config": {"prebuilt_voice_config": {"voice_name": voice}},
                     "language_code": VOICE_LANGUAGE_CODE}
                    if VOICE_LANGUAGE_CODE else
                    {"voice_config": {"prebuilt_voice_config": {"voice_name": voice}}}
                )
            },
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "system_instruction": {
                "parts": [{"text": system_prompt}]
            },
        }
        if _tb != "":
            setup_inner["generation_config"]["thinking_config"] = {"thinking_budget": int(_tb)}
        # End-of-turn VAD tuning (Etap 0 latency): the default waits a long tail of
        # silence before deciding the user finished -- the biggest chunk of perceived
        # lag with pause-heavy elderly speech. Env-driven; unset = API defaults.
        _eos_sens = os.environ.get("VOICE_EOS_SENSITIVITY", "").strip().upper()
        _eos_sil = os.environ.get("VOICE_EOS_SILENCE_MS", "").strip()
        _aad = {}
        if _eos_sens in ("HIGH", "LOW"):
            _aad["end_of_speech_sensitivity"] = "END_SENSITIVITY_" + _eos_sens
        if _eos_sil.isdigit():
            _aad["silence_duration_ms"] = int(_eos_sil)
        if _aad:
            setup_inner["realtime_input_config"] = {"automatic_activity_detection": _aad}
        # Context compression (Etap 0 latency): turn latency GROWS with session
        # audio context (measured 1.3s -> 5.2s -> 13.4s within one probe session).
        # Sliding window keeps the live context bounded. Env-driven; unset = off.
        _cw_trig = os.environ.get("VOICE_CTX_TRIGGER_TOKENS", "").strip()
        if _cw_trig.isdigit():
            _cw_tgt = os.environ.get("VOICE_CTX_TARGET_TOKENS", "").strip()
            setup_inner["context_window_compression"] = {
                "trigger_tokens": int(_cw_trig),
                "sliding_window": ({"target_tokens": int(_cw_tgt)} if _cw_tgt.isdigit() else {}),
            }
        if brin_tool_decl:
            setup_inner["tools"] = brin_tool_decl
            # AUTO (default): the model freely decides whether to delegate (send_message),
            # check mail (check_messages), change voice (set_voice), or just talk. The old
            # ANY-force existed to stop hallucinated actions when ask_brin was the only door;
            # now the thin tools cannot DO anything (they only queue/read mail), so a false
            # "done" is structurally impossible and AUTO is both safe and more natural. Set
            # VOICE_TOOL_MODE=ANY/NONE to force a tool call every turn.
            _tmode = os.environ.get("VOICE_TOOL_MODE", "AUTO").strip().upper()
            if _tmode in ("ANY", "NONE"):
                setup_inner["tool_config"] = {
                    "function_calling_config": {
                        "mode": _tmode,
                        "allowed_function_names": ["send_message", "check_messages"],
                    }
                }
        # [setup] log: acceptance checks read speech_config + tool count from here
        _tools_n = (len(setup_inner["tools"][0].get("function_declarations", []))
                    if setup_inner.get("tools") else 0)
        print(f"[setup] model={model} speech_config={json.dumps(setup_inner['generation_config']['speech_config'], ensure_ascii=False)} tools={_tools_n}", flush=True)
        setup = {"setup": setup_inner}
        await gemini_ws.send(json.dumps(setup))
        setup_resp = await gemini_ws.recv()
        print(f"[WS] Step 7 OK: Gemini setup complete")

        # Session transcript from browser SpeechRecognition
        session_transcript = []

        # Step 8: Ready
        await log_message(session_id, "server", "gemini_connected")
        await client_ws.send_json({"type": "status", "text": "ready", "voice": voice})
        print(f"[WS] Step 8: sent 'ready' to client. Session {session_id} fully initialized.")

        # Trigger Gemini to speak first. Greet only on a real arrival; a quick reconnect
        # after a drop should resume, not re-greet. Decide by the gap since this uid's
        # previous session (< 10 min => reconnect; else new/return => greet).
        _gap_min = None
        try:
            async with aiosqlite.connect(DB_PATH) as _gdb:
                _gr = await _gdb.execute_fetchall(
                    "SELECT started_at FROM sessions WHERE uid=? AND id<>? ORDER BY started_at DESC LIMIT 1",
                    (uid, session_id))
            if _gr:
                _prev = datetime.fromisoformat(str(_gr[0][0]).replace("Z", "+00:00"))
                if _prev.tzinfo is None:
                    _prev = _prev.replace(tzinfo=timezone.utc)
                _gap_min = (datetime.now(timezone.utc) - _prev).total_seconds() / 60.0
        except Exception as _ge:
            print("[greet] gap calc failed: %s" % _ge)
        if _gap_min is not None and _gap_min < 10:
            _greet_kind = "reconnect"
            _greet_txt = ('(the caller just RECONNECTED after a brief drop, only minutes ago. Do NOT greet '
                          'again and do NOT re-introduce yourself. Say ONE short line that you are back, in '
                          'their language, for example "Снова на связи, продолжаем", then wait for them. Do '
                          'not summarize the past conversation.)')
        else:
            _greet_kind = "fresh"
            _greet_txt = ('(the caller just connected. Greet them briefly and warmly, by name if you know it. '
                          'Do NOT summarize past conversations and do NOT claim any past action. Then wait for '
                          'them to speak.)')
        if _interp["on"]:
            # Restored interpreter mode on a reconnect: stay SILENT (no companion
            # greeting -> no overlapping greetings), re-show the badge, re-arm the
            # strict interpreter prompt so translation continues cleanly.
            try:
                await client_ws.send_json({"type": "interpreter", "on": True, "lang": _interp["lang"]})
            except Exception:
                pass
            _lname = _IL_NAME.get(_interp["lang"], _interp["lang"] or "English")
            try:
                await gemini_ws.send(json.dumps({"client_content": {"turns": [{"role": "user", "parts": [{"text": ("[You are RESUMING interpreter mode: a silent two-way interpreter between Russian and " + _lname + ". Output ONLY the translation of what the speaker says into the other language and NOTHING else -- no greeting, no 'снова на связи', no filler. Say nothing now; wait for the next phrase. If the speaker says 'Лукас ...', that is a command to you, do not translate it.]")}]}], "turn_complete": True}}))
            except Exception:
                pass
            print("[WS] Step 9: interpreter restored (silent)")
        else:
            if user.get("verified") and _consent_needed[0] and _role[0] != "caregiver":
                # RECIPIENTS ONLY. The disclosure is about her speech: that it is
                # remembered, that her family will read it, how long it is kept. Read to
                # a caregiver it is not merely useless, it is addressed to the wrong
                # person -- it told the family member that updates about him would go to
                # his family, and then asked him to agree to it. Nothing was written,
                # because record_consent only matches a care recipient, but the question
                # should never have been asked. _consent_needed is computed from the
                # person row for every role; the greeting is where it has to be filtered.
                # The disclosure has to state what is actually true, including the
                # parts that are uncomfortable: the family can read what was said.
                # Consent to "I share short updates" was never consent to that (#2802).
                _greet_txt = _greet_txt + (" ALSO, one time only (consent disclosure): warmly and simply tell "
                    "them, in a few short sentences: you remember your conversations and share short updates "
                    "with their family about how they are; their family can also read what was said; you keep "
                    "the recordings for about a month and then they are erased; in an emergency you will always "
                    "get help; and they can ask you at any time which conversations you have and tell you to "
                    "delete any of them. Then ask if that is okay, and let them answer. If what comes back is "
                    "not a clear yes or no -- a question back, their name, a change of subject -- do not treat "
                    "it as an answer: say the question again, shorter and simpler, and wait. Do not move on to "
                    "anything else until they have actually answered.")
                _awaiting_consent[0] = True
            elif _ann_pending:
                # Her family left her something. It goes in the FIRST reply, not "early
                # in the call": the greeting ends by telling the model to wait for her,
                # and that is the last thing it reads before speaking. The message was
                # not said on two consecutive calls with the DELIVER block alone.
                # Not stacked on top of the consent disclosure -- a first call that also
                # has to explain what is remembered and ask her permission is already a
                # lot to hear at once, and the entry survives to the next call now.
                #
                # ON A RECONNECT TOO. That branch exists so a dropped call does not greet
                # twice; it was never meant to hold a message back. Calling again within
                # ten minutes -- what a dropped line looks like, and what an older person
                # fumbling with a phone looks like -- skipped delivery every time. An
                # entry still pending is one that was never said, so there is nothing to
                # repeat: the opening line differs, the delivery does not.
                _lines = ""
                for _ap in _ann_pending:
                    _s = (_ap.get("source") or "").strip()
                    _lines += ("\n  - from %s: %s" % (_s, _ap["text"])) if _s else ("\n  - %s" % _ap["text"])
                _open = ("say ONE short line that you are back, in their language, and do NOT greet again "
                         "or re-introduce yourself"
                         if _greet_kind == "reconnect" else
                         "greet them in ONE short warm line, by name")
                if _unread_total[0] > _MSG_SPEAK_LIMIT:
                    # A pile is not read out. Saying ten messages to someone who cannot
                    # look back at them delivers none of them, so say how many there are
                    # and let her decide. The entries stay unspent until actually spoken.
                    _greet_txt = (
                        "(the caller is on the line: " + _open + ". Then tell them, in the same reply, that "
                        "their family has left them %d messages, and ask simply whether they would like to "
                        "hear them now. Do NOT read any of them yet and do NOT summarise them. If they say "
                        "yes, use check_messages. Do NOT summarize past conversations and do NOT claim any "
                        "past action.)" % _unread_total[0])
                else:
                    _greet_txt = (
                        "(the caller is on the line: " + _open + ". Then, in the SAME reply, pass on what their "
                        "family left for them -- in your own words, warmly, saying who each one is from:" + _lines +
                        "\nSay what the message SAYS. Do not merely tell them a message exists, and do not ask "
                        "whether they want to hear it. Do NOT summarize past conversations and do NOT claim any "
                        "past action. Then wait for them.)")
            greet_msg = {
                "client_content": {
                    "turns": [{"role": "user", "parts": [{"text": _greet_txt}]}],
                    "turn_complete": True
                }
            }
            await gemini_ws.send(json.dumps(greet_msg))
            try:
                await client_ws.send_json({"type": "interpreter", "on": False})
            except Exception:
                pass
            print("[WS] Step 9: greeting gap_min=" + (str(round(_gap_min, 1)) if _gap_min is not None else "new"))

        # --- instrumentation + single-writer lock on the Gemini WS ---
        # Two coroutines write to gemini_ws (audio loop + the tool_response task);
        # websockets forbids concurrent sends -> interleaved frames -> 1011. Serialize
        # every send through one lock and log a timestamped event trail (EV).
        import time as _time
        _ev_n = [0]
        _ev_t0 = _time.monotonic()
        _last = {"recv": "-", "send": "-"}
        _audio_sends = [0]
        _cancelled = set()  # tool-call ids Gemini cancelled (user interrupted)
        def _ev(tag):
            _ev_n[0] += 1
            print(f"[EV {_ev_n[0]:04d} t={_time.monotonic()-_ev_t0:6.2f}] {tag}", flush=True)
        _spoke = [False]
        _suppress_audio = [False]  # barge-in: drop the interrupted turn's audio tail until it closes
        _last_audio_out = [time.monotonic()]  # last audio byte sent to client (liveness P2)
        _gate_mute = [False]  # nothing to gate: identity was settled before the socket opened
        _rep_mute = [False]         # muted while the client speaks a verbatim repeat (#2758)
        _liveness_nudged = [False]  # already nudged for the current one-way stall
        _bot_buf = []  # accumulate Alex's streamed transcript fragments
        _user_buf = []  # accumulate the user's streamed input-transcription fragments
        _relayed_ids = set()  # colleague-reply ids already spoken this call (check_messages de-dupe)
        _last_user_ts = [time.monotonic()]  # when the USER last spoke (idle watchdog)
        _checked_in = [False]  # idle watchdog already asked "anything else?"
        _my_sent_ids = set()  # bus ids of messages THIS agent originated (so the relay
                              # watcher does not announce the agent's own delegations)
        _cam = cameramod.CameraTurn()  # bounded here, never trusted to the page
        _cam_frame = asyncio.Event()   # set when a frame lands OR the page gives up
        _cam_recent = [0.0]            # when the camera was last used
        # WHY A REQUEST NUMBER (#2980): one Event per connection meant a late frame from an
        # earlier look could satisfy the wait of a newer one, and he would read out a
        # picture of something she had already stopped pointing at. Every look now carries
        # a number and the page echoes it back; anything else is stale and dropped.
        _cam_req = [0]
        _cam_fail = [""]               # why the page gave up, empty when a frame arrived
        _cam_busy = [False]            # a look is already in flight
        _tool_called_turn = [False]  # did a real toolCall happen this model turn?
        _pending_del = {}    # conversation awaiting her spoken confirmation before deletion
        _last_listed = []    # the conversations just read out ("delete the second one")
        _bg_fired = [False]  # break-glass fired once this session
        _bg_fired_ts = [0.0]  # when break-glass last fired (suppress duplicate model delegation)
        _action_results = []  # ADR-018 async: finished background ask_brin results awaiting announce
        async def _cev(text):
            """Push a human-readable debug event to the page (listening/tool/speaking)."""
            try:
                await client_ws.send_json({"type": "event", "text": text})
            except Exception:
                pass
        async def _flush_user():
            nonlocal uid, memory, user  # rc8 fix: user is rebound at the identity-switch below (get_or_create_user); without nonlocal, _flush_user treats user as local and the read above crashes UnboundLocalError, killing every turn
            """Join the user's buffered input-transcription fragments into ONE phrase
            and record it once. 2.5 native-audio streams the transcript syllable by
            syllable; without this each syllable became its own log line and bus row.
            No-op when the buffer is empty (safe to call at any boundary)."""
            if not _user_buf:
                return
            phrase = " ".join("".join(_user_buf).split())  # raw-concat: 2.5 deltas carry own spacing; space-join split words ("Сколь ко")
            _user_buf.clear()
            if not phrase:
                return
            _last_user_ts[0] = time.monotonic()  # the caller is active -> reset idle watchdog
            if _rep_mute[0]:
                # She has spoken, so whatever the server was saying has been heard or
                # interrupted. Holding the mute on a timer past this point swallowed the
                # answer to her own yes and left her in silence, which the liveness
                # watchdog then reported as a stall (#2758).
                _rep_mute[0] = False
            _checked_in[0] = False
            session_transcript.append("USER: " + phrase)
            try:
                await log_message(session_id, "in", "transcript", text=phrase)
            except Exception:
                pass
            print(f"[Session {session_id}] User said: {phrase[:120]}")
            await _cev("heard: " + phrase)
            if _awaiting_consent[0] and phrase:
                # What she said next is not automatically an answer to what was asked.
                # Classify it, and record only a real one: a non-answer leaves the
                # question open and Lukas asks again, which costs her a few seconds --
                # where the alternative is a registry that claims she agreed (#2903).
                _cv = await judge_consent(phrase)
                _cans = _cv.get("answer", "unclear")
                if _cans == "unclear":
                    _consent_tries[0] += 1
                    if _consent_tries[0] >= CONSENT_MAX_TRIES:
                        _awaiting_consent[0] = False
                        print(f"[Session {session_id}] CONSENT not answered in "
                              f"{_consent_tries[0]} turns -- recording nothing")
                    else:
                        print(f"[Session {session_id}] CONSENT unclear, still asking: {phrase[:60]!r}")
                else:
                    _awaiting_consent[0] = False
                    _consent_needed[0] = False
                    try:
                        import httpx as _hxc
                        async with _hxc.AsyncClient(timeout=6) as _cc:
                            await _cc.post(f"{CORE_API_URL}/api/consent",
                                           json={"voice_uid": uid, "text": phrase,
                                                 "version": CONSENT_VERSION,
                                                 "decision": "granted" if _cans == "yes" else "declined"},
                                           headers=_cp_headers())
                        print(f"[Session {session_id}] CONSENT {_cans}: {phrase[:60]}")
                    except Exception as _ce:
                        print(f"[consent] record failed: {type(_ce).__name__}")
            async def _fire_break_glass(_text, _source, _kind="medical"):
                # Single fire per call, whichever path gets there first: the family must
                # not receive the same emergency twice, and the model must not be told to
                # drop everything twice in one conversation.
                if _bg_fired[0]:
                    return
                _bg_fired[0] = True
                _bg_fired_ts[0] = time.monotonic()
                print(f"[Session {session_id}] BREAK-GLASS ({_source}/{_kind}): {_text[:80]}")
                await log_message(session_id, "server", "break_glass",
                                  text=("%s|%s|%s" % (_source, _kind, _text))[:200])
                try:
                    import httpx as _hxbg
                    async with _hxbg.AsyncClient(timeout=8) as _cbg:
                        await _cbg.post(f"{CORE_API_URL}/api/alerts/break-glass",
                                        json={"voice_uid": uid, "text": _text,
                                              "session_id": session_id, "kind": _kind}, headers=_cp_headers())
                except Exception as _bge:
                    print(f"[break-glass] cp alert failed: {type(_bge).__name__}")
                try:
                    await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[SYSTEM NOTE, do not read this aloud verbatim: the caller may be in a medical emergency. Stop normal conversation immediately. In the language the caller is speaking, calmly and urgently tell them to call their local emergency services right now, or to get someone nearby to help, and that you are staying with them. Ask if they are okay and whether someone is with them. Do NOT give medical advice or a diagnosis. The family has ALREADY been alerted automatically -- do NOT use send_message or say you are messaging the family; just stay with the caller.]"}]}], "turn_complete": True}}, "break_glass")
                except Exception as _bie:
                    print(f"[break-glass] inject failed: {_bie}")

            if not _bg_fired[0] and not _interp["on"]:
                # MEASURED, and it changed the design (#2824). On the 26-case set the
                # judge alone reaches recall 0.917 / precision 1.000, while the substring
                # list reaches 0.250 / 0.375 and contributes NOT ONE true positive the
                # judge misses -- only five false alarms: a neighbour's heart attack, a
                # doctor's instruction repeated back, a fall a year ago, laughing until
                # out of breath. Keeping it in the firing path would buy half a second of
                # speed by emailing her family about a film she watched.
                # So the judge decides, and the list covers ONLY the degraded case where
                # the judge could not run at all. When we cannot think, we fall back to a
                # crude filter rather than to silence.
                async def _judge_and_maybe_fire(_p, _ctx):
                    _v = await judge_distress(_p, _ctx)
                    if _v.get("emergency"):
                        await _fire_break_glass(_p, "judge", _v.get("kind", "medical"))
                    elif not _v.get("ok") and _is_distress(_p):
                        await _fire_break_glass(_p, "phrase-list-fallback")
                asyncio.create_task(_judge_and_maybe_fire(phrase, "\n".join(session_transcript[-4:])))

            # Interpreter mode (task #2778): deterministic enter/exit. EXIT must be
            # caught here -- in-mode the model would just translate "хватит переводить".
            _imode, _ilang = await detect_interpreter(phrase, _caller_lang[0])
            if _interp["on"] and _imode == "exit":
                _interp["on"] = False
                _interp["lang"] = None
                _interp_persist.pop(uid, None)
                try:
                    await client_ws.send_json({"type": "interpreter", "on": False})
                    await client_ws.send_json({"type": "interrupt"})
                except Exception:
                    pass
                try:
                    await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[INTERPRETER MODE OFF. You are Lukas again, the warm companion. Say one short line that you have stopped translating, then continue normally.]"}]}], "turn_complete": True}}, "interp_off")
                except Exception:
                    pass
                print(f"[Session {session_id}] INTERPRETER OFF")
            elif (not _interp["on"]) and _imode == "enter":
                _interp["on"] = True
                _interp["lang"] = _ilang
                _interp_persist[uid] = {"on": True, "lang": _ilang, "ts": datetime.now(timezone.utc).timestamp()}
                _lname = _IL_NAME.get(_ilang, _ilang)
                try:
                    await client_ws.send_json({"type": "interpreter", "on": True, "lang": _ilang})
                    await client_ws.send_json({"type": "interrupt"})
                except Exception:
                    pass
                try:
                    await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": ("[INTERPRETER MODE ON. You are now a SILENT two-way interpreter between Russian and " + _lname + ". From now on, whatever the speaker says, output ONLY its translation into the OTHER language (Russian->" + _lname + ", " + _lname + "->Russian) and NOTHING else: no greeting, no acknowledgement, no apology, no filler like 'жду', no commentary, no questions. Translate first person as first person, faithfully. The ONE exception: if the speaker addresses you by name ('Лукас ...'), that is a command to YOU -- obey it, do not translate it. Say nothing now; wait silently for the first phrase to translate.]")}]}], "turn_complete": True}}, "interp_on")
                except Exception:
                    pass
                print(f"[Session {session_id}] INTERPRETER ON -> {_ilang}")
            # Conversation deletion (#2802): her own data, erased on her word alone --
            # no caregiver approval, ACL AI principle 1 outranks the family loop. The
            # SERVER decides and executes; the model only speaks. Suppressed while
            # interpreting, where the caller's words are someone else's speech.
            if user.get("verified") and not _interp["on"]:
                _pd_sid = _pending_del.get("session_id")
                if _pd_sid and (time.monotonic() - _pending_del.get("ts", 0)) > 120:
                    _pending_del.clear()   # stale: a later unrelated "да" must not delete
                    _pd_sid = None
                if _pd_sid:
                    _cfm = await detect_confirm(phrase, _caller_lang[0])
                    if _cfm == "yes":
                        _pd_seq = _pending_del.get("seq")
                        _pending_del.clear()
                        _done = await delete_conversation(uid, _pd_sid)
                        await log_message(session_id, "server",
                                          "conversation_deleted" if _done else "conversation_delete_failed",
                                          text=f"seq={_pd_seq} sid={_pd_sid}")
                        if _done:
                            _dnote = ("[SYSTEM NOTE, do not read aloud verbatim: conversation %s is now deleted -- "
                                      "the recording, your notes and what you had learned from it are gone from your "
                                      "side. Tell her briefly and warmly that it is done. Say it is deleted on YOUR "
                                      "side; do NOT claim it is gone from anywhere else, because anything already "
                                      "passed on to her family cannot be taken back.]" % _pd_seq)
                        else:
                            _dnote = ("[SYSTEM NOTE, do not read aloud verbatim: the deletion FAILED. Tell her "
                                      "honestly that you could not delete it and that you will let her family know. "
                                      "Never say it worked.]")
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": _dnote}]}], "turn_complete": True}}, "conv_delete")
                        except Exception:
                            pass
                        print(f"[Session {session_id}] CONVERSATION DELETE seq={_pd_seq} ok={_done}")
                    elif _cfm == "no":
                        _pending_del.clear()
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[SYSTEM NOTE, do not read aloud verbatim: she declined. NOTHING was deleted. Say that in one short warm line and carry on.]"}]}], "turn_complete": True}}, "conv_delete_no")
                        except Exception:
                            pass
                        print(f"[Session {session_id}] CONVERSATION DELETE declined")
                else:
                    _dtarget = await detect_delete(phrase, just_listed=bool(_last_listed),
                                                   language=_caller_lang[0])
                    if _dtarget is not None:
                        _cdel = await find_conversation(uid, _dtarget, client_tz, _last_listed)
                        if _cdel:
                            _pending_del.update({"session_id": _cdel["session_id"],
                                                 "seq": _cdel["seq"], "ts": time.monotonic()})
                            # The question is spoken by the SERVER, in fixed words, and the
                            # model is muted while it is said. It used to be a note asking
                            # the model to ask her, and generation had already begun: she
                            # heard "я не умею удалять разговоры" first, which is false,
                            # and the real question second.
                            # The list fields are English by design: they are read by the
                            # MODEL, which renders them in her language. This sentence is
                            # not read by the model, it is spoken to her as written, so it
                            # needs the words she actually uses.
                            _topic = (_cdel["topic"] or "")[:80]
                            _when_en = _cdel["when"] or str(_cdel.get("date") or "")
                            _ask_en = ("Delete conversation number %s, %s at %s? %sSay yes or no."
                                       % (_cdel["seq"], _when_en, _cdel["time"],
                                          ("It is the one about %s. " % _topic) if _topic else ""))
                            _ask_del = await say_in(_ask_en, _caller_lang[0])
                            _rep_mute[0] = True
                            try:
                                await client_ws.send_json({"type": "interrupt"})
                                await client_ws.send_json({"type": "say", "text": _ask_del,
                                                           "lang": _caller_lang[0] or "en"})
                            except Exception:
                                pass
                            window_add(uid, BOT_LABEL, _ask_del)
                            session_transcript.append(f"{BOT_LABEL}: {_ask_del}")
                            try:
                                await log_message(session_id, "out", "transcript", text=_ask_del)
                            except Exception:
                                pass

                            async def _unmute_after_ask():
                                await asyncio.sleep(max(2.5, min(12.0, len(_ask_del) / 12.0)))
                                _rep_mute[0] = False
                            asyncio.create_task(_unmute_after_ask())
                            _dnote = ("[SYSTEM NOTE, do not read aloud: the system has ALREADY asked her, out loud, "
                                      "whether to delete conversation %s. Say nothing now; wait for her yes or no. "
                                      "Do not repeat the question, do not offer alternatives, and never say you "
                                      "cannot delete conversations -- you can, the system does it on her word.]"
                                      % _cdel["seq"])
                            print(f"[Session {session_id}] CONVERSATION DELETE pending seq={_cdel['seq']} (server asked)")
                        else:
                            _dnote = ("[SYSTEM NOTE, do not read aloud verbatim: there is no conversation with that "
                                      "number. Say so plainly, offer to read out the ones you do have, and delete "
                                      "nothing.]")
                            print(f"[Session {session_id}] CONVERSATION DELETE target not found: {_dtarget}")
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": _dnote}]}], "turn_complete": True}}, "conv_delete_ask")
                        except Exception:
                            pass
            # ASKED AGAIN. The prompt rule above is the general instruction; this is the
            # server noticing the specific case, because a rule stated once at the top of
            # a long prompt loses to the pull of being helpful. Detection is exact-ish
            # (normalised, near-identical), never a judgement about meaning.
            _looks_again = any(w in (phrase or "").lower() for w in (
                "посмотр", "погляд", "глянь", "прочит", "почитай", "подивись", "глян",
                "look", "read this", "see this"))
            if user.get("verified") and not _interp["on"] and not _looks_again:
                _un = _del_norm(phrase)
                if len(_un) > 8:
                    import difflib as _dl
                    _dup = next((p for p in _user_said_before
                                 if _dl.SequenceMatcher(None, p, _un).ratio() >= 0.72), None)
                    if _dup:
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[SYSTEM NOTE, do not read aloud: she just asked something she already asked in this call. You answered it. Do NOT deliver that answer again -- reply in ONE short line that nothing has changed since you told her, then let her lead.]"}]}], "turn_complete": True}}, "asked_again")
                        except Exception:
                            pass
                    _user_said_before.append(_un)

            # SAY IT AGAIN, IN THE SAME WORDS. Asked to repeat, the model re-tells in new
            # words every time (measured: N31). For someone who did not hear, a new
            # sentence is a new problem. So the server replays the previous line verbatim
            # through the client's own voice and keeps the model quiet for that turn.
            # Not while she is pointing a camera: "включился?", "видно?", "а теперь?" are
            # questions about what he can see, and replaying his last sentence answers a
            # question she did not ask, in a robot voice, over the top of him.
            _looking_now = (time.time() - _cam_recent[0]) < 20
            if (user.get("verified") and not _interp["on"] and _last_said[0]
                    and not _looking_now
                    and await detect_repeat_request(phrase, _caller_lang[0])):
                _rep_mute[0] = True
                try:
                    await client_ws.send_json({"type": "interrupt"})
                except Exception:
                    pass
                try:
                    await client_ws.send_json({
                        "type": "say", "text": _last_said[0],
                        "lang": "ru-RU" if (memory.get("profile", {}).get("language") or "ru").lower().startswith(("ru", "\u0440\u0443")) else "en-US"})
                except Exception:
                    pass
                await log_message(session_id, "server", "verbatim_repeat", text=_last_said[0][:200])
                print(f"[Session {session_id}] VERBATIM REPEAT: {_last_said[0][:80]}")
                # It WAS said to her, by the client, so it belongs in the record exactly
                # once more: the transcript should show what she actually heard.
                window_add(uid, BOT_LABEL, _last_said[0])
                session_transcript.append(f"{BOT_LABEL}: {_last_said[0]}")
                try:
                    await log_message(session_id, "out", "transcript", text=_last_said[0])
                except Exception:
                    pass

                async def _unmute_after_replay():
                    # Long enough for the client to finish speaking it back; the model is
                    # not told anything, so nothing is generated to compete with it.
                    await asyncio.sleep(max(2.0, min(12.0, len(_last_said[0]) / 12.0)))
                    _rep_mute[0] = False
                asyncio.create_task(_unmute_after_replay())
                return

            # SIGN OUT. Asked for explicitly, confirmed out loud, then done by the server.
            # This is what lets one browser be two people: a caregiver signs out and the
            # person being cared for signs in with her own phrase, on the same machine.
            if user.get("verified") and not _interp["on"]:
                if _pending_logout[0] and (time.monotonic() - _pending_logout[0]) < 90:
                    _cfm = _detect_confirm(phrase)
                    # _detect_confirm answers "yes"/"no"/None, never a boolean. The first
                    # version of this branch compared with , so a signed-out
                    # confirmation could never match and "да" did nothing at all.
                    if _cfm == "yes":
                        _pending_logout[0] = 0.0
                        _ok = False
                        try:
                            _ok = await cp_logout_device(device_secret)
                        except Exception as _le:
                            print(f"[logout] failed: {type(_le).__name__}")
                        await log_message(session_id, "server", "logout", text="ok=%s" % _ok)
                        _say_out = ("Готово. Чтобы вернуться, попросите родных прислать новую ссылку. До свидания."
                                    if _ok else
                                    "Не получилось выйти. Попробуйте ещё раз или скажите родным.")
                        try:
                            await client_ws.send_json({"type": "say", "text": _say_out, "lang": "ru-RU"})
                        except Exception:
                            pass
                        if _ok:
                            await asyncio.sleep(4)
                            try:
                                await client_ws.send_json({"type": "end_call"})
                                await client_ws.close()
                            except Exception:
                                pass
                        return
                    if _cfm == "no":
                        _pending_logout[0] = 0.0
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[SYSTEM NOTE, do not read aloud: they decided NOT to sign out. Say one short line that everything stays as it is, and carry on.]"}]}], "turn_complete": True}}, "logout_cancel")
                        except Exception:
                            pass
                        return
                elif await detect_logout(phrase, _caller_lang[0]):
                    _pending_logout[0] = time.monotonic()
                    # Confirmed out loud and by the SERVER's fixed wording, because the
                    # consequence lands on the next call, when this person may not be the
                    # one holding the phone.
                    _who = _person_name[0] or ""
                    _ask = ("Выйти из аккаунта%s? В следующий раз, чтобы войти, нужно будет "
                            "назвать пароль голосом. Скажите да или нет."
                            % ((" " + _who) if _who else ""))
                    try:
                        await client_ws.send_json({"type": "say", "text": _ask, "lang": "ru-RU"})
                    except Exception:
                        pass
                    await log_message(session_id, "server", "logout_asked")
                    return

            # The spoken access gate lived here, and it is gone.
            #
            # It scored an utterance against a stored phrase by set intersection, so a long
            # list of ordinary words matched any phrase whose words it happened to contain,
            # and the speaker was admitted as that person. It compared against every enrolled
            # person in every family, with no attempt limit and no failure logging, reachable
            # from speech over the public endpoint. None of that was fixable by tightening the
            # comparison: a sentence a microphone can hear is not a secret.
            #
            # Who is on the line is decided before this loop is reached, by the device
            # credential, at connection time. An unenrolled device never gets this far.
        gemini_send_lock = asyncio.Lock()
        async def _gsend(obj, tag):
            _last["send"] = tag
            if tag == "audio":
                _audio_sends[0] += 1
                if _audio_sends[0] % 100 == 1:
                    _ev(f"SEND audio (#{_audio_sends[0]})")
            else:
                _ev(f"SEND {tag}")
            async with gemini_send_lock:
                await gemini_ws.send(json.dumps(obj))

        async def client_to_gemini():
            try:
                while True:
                    data = await client_ws.receive_json()
                    if data.get("type") == "transcript":
                        # Browser SpeechRecognition transcript
                        text = data.get("text", "").strip()
                        if text:
                            session_transcript.append(text)
                            await log_message(session_id, "in", "transcript", text=text)
                            print(f"[Session {session_id}] Transcript: {text[:80]}")
                        continue
                    elif data.get("type") == "audio_chunk":
                        raw_size = len(data["audio"]) * 3 // 4
                        cost["input_bytes"] += raw_size
                        msg = {
                            "realtime_input": {
                                "audio": {
                                    "data": data["audio"],
                                    "mime_type": "audio/pcm;rate=16000"
                                }
                            }
                        }
                        await _gsend(msg, "audio")
                    elif data.get("type") == "image_chunk":
                        # The bytes go straight into the live session and are dropped.
                        # Nothing here writes them anywhere, by design.
                        if int(data.get("req") or 0) != _cam_req[0]:
                            print(f"[camera] frame refused: stale look "
                                  f"{data.get('req')} (current {_cam_req[0]})")
                            continue
                        ok, why = _cam.accept(len(data.get("image") or ""))
                        if not ok:
                            print(f"[camera] frame refused: {why}")
                            continue
                        await _gsend({"realtime_input": {"video": {
                            "data": data["image"], "mime_type": "image/jpeg"}}}, "image")
                        _cam_fail[0] = ""
                        _cam_frame.set()
                    elif data.get("type") == "camera_failed":
                        # The page gave up rather than hanging. Before #2980 this message did
                        # not exist: a look that produced no frame simply went quiet, and the
                        # only evidence was nine seconds of silence he had to explain away.
                        if int(data.get("req") or 0) != _cam_req[0]:
                            continue
                        _cam.close()
                        _cam_fail[0] = str(data.get("reason") or "unknown")
                        print(f"[camera] the page gave up: {_cam_fail[0]}")
                        _cam_frame.set()
                    elif data.get("type") == "light_state":
                        _on, _sup = bool(data.get("on")), bool(data.get("supported"))
                        print(f"[camera] light {'on' if _on else 'off'}"
                              f"{'' if _sup else ' (unsupported on this phone)'}")
                        _note = ("[SYSTEM NOTE, do not read aloud verbatim: %s. Say it in one short "
                                 "line in her language and carry on.]" % (
                                     "the light is now on" if (_on and _sup) else
                                     "the light is now off" if (not _on and _sup) else
                                     "this phone does not let a browser switch its torch on, so you "
                                     "cannot give her light; suggest a lamp or a window instead and "
                                     "do not offer the light again in this call"))
                        await _gsend({"client_content": {"turns": [{"role": "user", "parts": [
                            {"text": _note}]}], "turn_complete": True}}, "light_state")
                    elif data.get("type") == "camera_done":
                        _cam.close()
                        print(f"[camera] burst complete, {_cam.total} frames this session"
                              f"{' (closer)' if data.get('closer') else ''}"
                              f"{' (torch on)' if data.get('light_on') else ''}")
                        if data.get("light_requested") and not data.get("light_on"):
                            # Tell him it failed, so he does not promise her a light that
                            # never came on. A phone without torch control is common.
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": (
                                "[SYSTEM NOTE, do not read aloud verbatim: the torch could not be turned on "
                                "on this phone. If the picture was too dark, say in one short line that you "
                                "cannot switch her light on from here and ask her to move nearer a lamp or "
                                "a window. Do not offer the light again in this call.]")}]}],
                                "turn_complete": True}}, "torch_failed")
                    elif data.get("type") == "camera_denied":
                        _cam.close()
                        print("[camera] the browser refused the camera")
                        await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": (
                            "[SYSTEM NOTE, do not read aloud verbatim: the camera could not be opened, "
                            "the browser did not allow it. In ONE short line, in the caller language, "
                            "say you cannot see anything because the camera is not allowed on this phone "
                            "and that whoever set the phone up has to allow it once. Then carry on "
                            "normally. Do not offer to try again.]")}]}], "turn_complete": True}}, "camera_denied")
                    elif data.get("type") == "text":
                        await log_message(session_id, "in", "text", text=data["text"])
                        msg = {
                            "client_content": {
                                "turns": [{"role": "user", "parts": [{"text": data["text"]}]}],
                                "turn_complete": True
                            }
                        }
                        await _gsend(msg, "text")
                    elif data.get("type") == "update_name":
                        uname = data.get("name", "").strip()[:100]
                        if uname:
                            await update_user(uid, name=uname)
                            await log_message(session_id, "server", "name_set", text=uname)
            except (WebSocketDisconnect, Exception) as e:
                print(f"[Session {session_id}] Client done: {e}")
                _close_holder["reason"] = type(e).__name__
                _close_holder["code"] = str(getattr(e, "code", "")) or (str(e)[:60])
                # Close Gemini WS so gemini_to_client loop exits too
                if gemini_ws:
                    print(f"[Session {session_id}] Closing Gemini WS from client handler...")
                    await gemini_ws.close()

        async def _ask_brin(request_text: str):
            """Hand a request to Brin (the node agent alex). Returns (ok, payload):
            (True, content) on success, (False, error_text) on failure/timeout. Runs
            in the background (ADR-018 async), so the 150s bound never blocks the voice
            turn -- failures are intercepted by _ask_brin_bg into an IT ticket."""
            # Time the brin round-trip: ask_brin is the one slow tool (it spins a full
            # agent), so the debug strip shows how long it ran and what it returned --
            # request -> seconds -> answer, on the same flow.
            _t0 = time.monotonic()
            await _cev("brin <- " + (request_text or "")[:60])
            try:
                _principal = ""   # never from a header; see the note at connect time
                if _principal:
                    await _cev("auth: " + _principal)
                import httpx as _httpx
                async with _httpx.AsyncClient(timeout=150.0) as c:
                    r = await c.post(
                        f"{brin_url}/api/message",
                        headers={"X-API-Key": brin_api_key, "Content-Type": "application/json"},
                        json={"message": request_text, "agent": brin_agent, "channel": "voice",
                              "context": {"user_id": f"voice:{uid}", **({"principal": _principal} if _principal else {})}, "stream": False},
                    )
                    if r.status_code != 200:
                        print(f"[brin] error {r.status_code}: {r.text[:200]}")
                        await _cev("brin FAILED in %.1fs: HTTP %s" % (time.monotonic() - _t0, r.status_code))
                        return (False, f"brin HTTP {r.status_code}: {r.text[:500]}")
                    data = r.json()
                    for _a in (data.get("actions") or []):
                        try:
                            _nm = _a.get("name", "?")
                            _in = json.dumps(_a.get("input") or {}, ensure_ascii=False)
                            await _cev("brin: " + _nm + " " + _in[:80])
                        except Exception:
                            pass
                    _content = data.get("content") or "[Brin returned no content]"
                    await _cev("brin done in %.1fs: %s" % (time.monotonic() - _t0, _content[:80]))
                    return (True, _content)
            except _httpx.TimeoutException:
                await _cev("brin TIMEOUT in %.1fs" % (time.monotonic() - _t0))
                return (False, "timeout: brin did not respond within 150s")
            except Exception as e:
                print(f"[brin] call failed: {e}")
                await _cev("brin FAILED in %.1fs: %s" % (time.monotonic() - _t0, type(e).__name__))
                return (False, f"{type(e).__name__}: {e}")

        async def _create_ticket(request_text: str, error_text: str):
            """Error interception: deterministically file an IT ticket for a failed
            voice action (project it=4, tag internal:voice), independent of brin. The
            backend does this automatically -- the model never decides to report."""
            P = os.environ.get("LUKAS_PLANNER_URL", "").rstrip("/")
            H = {"Remote-User": "voice", "Content-Type": "application/json"}
            try:
                import httpx as _httpx
                title = "Voice action failed: " + (request_text[:80] or "(empty)")
                desc = (
                    "Auto-captured failure of a voice action (error interception).\n\n"
                    f"Request: {request_text}\n\nError: {error_text}\n\n"
                    f"Session: {session_id}\nUser uid: {uid}\n\n"
                    "Recent transcript:\n" + "\n".join(session_transcript[-25:])
                )
                async with _httpx.AsyncClient(timeout=10.0) as c:
                    r = await c.post(f"{P}/api/v1/tasks", headers=H, json={
                        "title": title[:200], "description": desc[:6000],
                        "project_id": 4, "priority": "high", "requester": "voice"})
                    if r.status_code not in (200, 201):
                        print(f"[ticket] create failed {r.status_code}: {r.text[:200]}")
                        return None
                    tid = (r.json() or {}).get("id")
                    if tid:
                        try:
                            await c.post(f"{P}/api/v1/tasks/{tid}/tags", headers=H,
                                         json={"tag": "internal:voice"})
                        except Exception as _tg:
                            print(f"[ticket] tag failed: {_tg}")
                        _ev(f"ticket #{tid} created")
                    return tid
            except Exception as _terr:
                print(f"[ticket] error: {_terr}")
                return None

        _ASK_BRIN_ACK = (
            "ACCEPTED: the action is running in the background. Tell the user BRIEFLY "
            "that you are on it (e.g. 'one moment, doing it'), and keep talking. "
            "Do NOT say it is done/sent/created/booked -- the result will arrive as a "
            "separate '[ACTION DONE]' message, and only then do you confirm."
        )

        async def _maybe_flush_actions():
            """Announce finished background actions, but only at a pause (not mid-speech),
            so we never talk over Alex. Called on completion and on every turnComplete.
            Each queued item is a fully-formed instruction for Gemini to relay."""
            if not _action_results or _spoke[0]:
                return
            msg = "\n\n".join(_action_results)
            _action_results.clear()
            try:
                await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": msg[:8000]}]}], "turn_complete": True}}, "action_done")
                _ev("action_done injected")
            except Exception as _aerr:
                print(f"[action] inject failed: {_aerr}")

        async def _verify_action(since_iso: str, actor: str):
            """Inline-verify (ADR-019): ground the announce on the REAL tool event,
            not brin's prose (which can inherit claude's hallucinated success). Query
            the event log for tool terminals from the configured agent in this action's
            window. Returns (verdict, detail): 'fail' if a tool.failed appeared (a
            real failure -- this is how a false 'done' gets caught); 'ok' if a
            tool.succeeded did; 'none' if no tool terminal (a plain answer / chat, or
            an uninstrumented tool -- nothing to contradict brin)."""
            try:
                async with httpx.AsyncClient(timeout=4.0) as c:
                    r = await c.get(f"{CORE_API_URL}/api/events",
                                    params={"actor": actor, "since": since_iso, "limit": 40},
                                    headers=_cp_headers({"Remote-User": "admin"}))
                evs = (r.json() or {}).get("events", []) if r.status_code == 200 else []
            except Exception as _ve:
                print(f"[verify] query failed: {_ve}")
                return ("none", None)
            failed = [e for e in evs if e.get("event_type") == "tool.failed"]
            succ = [e for e in evs if e.get("event_type") == "tool.succeeded"]
            if failed:
                p = failed[0].get("payload") or {}
                return ("fail", f"{failed[0].get('entity_id')}: {p.get('error', '')}"[:180])
            if succ:
                p = succ[0].get("payload") or {}
                return ("ok", f"{succ[0].get('entity_id')}: {str(p.get('result', ''))[:120]}")
            return ("none", None)

        async def _ask_brin_bg(request_text):
            """Run a brin action OFF the conversation turn, then queue an announcement
            for the next pause. Decouples 15-150s brin latency from the voice turn: the
            user keeps talking, the action lives independently, and speaking no longer
            cancels it. The announce is grounded on the real tool event (inline-verify),
            not brin's word; a real failure -> honest report + IT ticket."""
            from datetime import datetime, timezone, timedelta
            since = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
            ok, payload = await _ask_brin(request_text)
            verdict, detail = await _verify_action(since, f"agent:{brin_agent}")
            if verdict == "fail" or not ok:
                # A real tool.failed event (catches a false 'done'), or brin itself
                # failed -> honest report + ticket. Events override brin's prose.
                tid = await _create_ticket(request_text, detail or payload)
                ref = f", ticket #{tid}" if tid else ""
                item = ("[ACTION FAILED] Tell the user honestly and calmly: there was a "
                        "problem with this, you have already handed it to our tech team" + ref + ". "
                        "Do NOT invent success, do not say it is done.")
            else:
                # verdict 'ok' (a tool.succeeded confirms it) or 'none' (a plain answer
                # / non-action -- nothing contradicts brin). Relay brin's result.
                item = ("[ACTION DONE] " + payload + "\n"
                        "Tell this to the user now, briefly and naturally.")
            _action_results.append(item)
            await _maybe_flush_actions()

        async def _run_tool_calls(function_calls):
            """Execute Gemini function calls OFF the receive loop, then send the
            tool_response. Runs as a background task (ADR-018) so the Live WS keeps
            being read while brin works; blocking the loop triggers a 1011 session
            crash. ask_brin is acked immediately and run in the background (see
            _ask_brin_bg); set_voice and the rest answer inline."""
            function_responses = []
            for fc in function_calls:
                fname = fc.get("name", "")
                fargs = fc.get("args", {}) or {}
                fc_id = fc.get("id", "")
                print(f"[Session {session_id}] Tool call: {fname}({json.dumps(fargs, ensure_ascii=False)[:200]})")
                await _cev("tool: " + fname)
                if fname in ("whats_new_with_her", "leave_message_for_her"):
                    # The role is enforced by the server, not by the tool description. A
                    # prompt that says "caregivers only" is a request; this is a rule.
                    if _role[0] != "caregiver":
                        result = ("This is only available to a family caregiver. Do not use it, "
                                  "and do not mention it.")
                    elif fname == "whats_new_with_her":
                        try:
                            import httpx as _hxc
                            async with _hxc.AsyncClient(timeout=10) as c:
                                _cr = await c.get(f"{CORE_API_URL}/api/caregiver/context",
                                                  params={"voice_uid": uid}, headers=_cp_headers())
                            _cd = _cr.json() if _cr.status_code == 200 else {}
                            if not _cd.get("known"):
                                result = "Could not load anything for this caregiver. Say so plainly."
                            else:
                                _parts = []
                                for _m in _cd.get("unread") or []:
                                    _parts.append("Message from %s (%s): %s"
                                                  % (_m.get("from", ""), _m.get("when", ""), _m.get("text", "")))
                                for _p in _cd.get("recipients") or []:
                                    _line = "%s: last call %s" % (_p.get("name", ""), _p.get("last_call") or "no calls on record")
                                    if _p.get("recent"):
                                        _line += "; recently: %s" % _p["recent"]
                                    if _p.get("notable"):
                                        _line += "; worth a look: %s" % "; ".join(_p["notable"])
                                    _parts.append(_line)
                                result = ("\n".join(_parts) if _parts else
                                          "Nothing new: no unread messages and no calls on record. "
                                          "Say exactly that, do not invent anything.")
                        except Exception as _ce:
                            print(f"[caregiver] context failed: {type(_ce).__name__}")
                            result = "[ERROR] could not load it; say so honestly."
                    else:
                        _txt = (fargs.get("text") or "").strip()
                        _to = (fargs.get("to") or "").strip()
                        if not _txt:
                            result = "[ERROR] leave_message_for_her needs 'text'"
                        else:
                            try:
                                import httpx as _hxa
                                async with _hxa.AsyncClient(timeout=10) as c:
                                    _ar = await c.post(f"{CORE_API_URL}/api/caregiver/announce",
                                                       json={"voice_uid": uid, "text": _txt, "to": _to}, headers=_cp_headers())
                                _ad = _ar.json() if _ar.status_code == 200 else {}
                                if _ad.get("queued"):
                                    result = ("Queued for %s. Tell the caller it will be said to them on their "
                                              "NEXT call, not now." % ", ".join(_ad.get("to") or []))
                                elif _ad.get("ambiguous"):
                                    result = ("You look after more than one person: %s. Ask WHICH of them this "
                                              "message is for, then call this again with 'to' set. Do not guess."
                                              % ", ".join(_ad["ambiguous"]))
                                elif _ad.get("reason") == "no one by that name":
                                    result = "Nobody by that name is in your care. Say so and ask who they meant."
                                else:
                                    result = "Could not queue it. Say so plainly."
                            except Exception as _ae:
                                print(f"[caregiver] announce failed: {type(_ae).__name__}")
                                result = "[ERROR] could not queue it; say so honestly."
                elif fname == "ask_family_to_call":
                    # #2774 level 0. The browser could eventually bridge two humans
                    # directly, but an email that says "she wants to talk to you" is most
                    # of the value and needs no new infrastructure. What it must never do
                    # is imply a ring: she would sit waiting for a phone that is not going
                    # to light up.
                    _to = (fargs.get("to") or "").strip()
                    _note = (fargs.get("note") or "").strip()
                    if _interp["on"]:
                        result = "You are in interpreter mode -- just translate."
                    elif not _to:
                        result = "[ERROR] ask_family_to_call needs 'to'"
                    else:
                        try:
                            import httpx as _httpx
                            async with _httpx.AsyncClient(timeout=10.0) as c:
                                _cr = await c.post(f"{CORE_API_URL}/api/family/message",
                                                   json={"voice_uid": uid, "to": _to,
                                                         "text": _note, "kind": "callback"}, headers=_cp_headers())
                            _cd = _cr.json() if _cr.status_code == 200 else {}
                            if _cd.get("delivered"):
                                _names = ", ".join(_cd.get("to") or []) or _to
                                await _cev("callback request -> " + _names)
                                result = ("Asked %s to call her back (email + panel inbox). Tell her "
                                          "you have written to them and that they will call when they "
                                          "see it. Do NOT say they are being connected now." % _names)
                            else:
                                result = ("Could not reach anyone by that name in her family. Say so "
                                          "plainly and offer to pass a message instead.")
                        except Exception as _cerr:
                            print(f"[callback] failed: {type(_cerr).__name__}")
                            result = "[ERROR] could not send the request; say so honestly."
                elif fname == "send_message":
                    # Thin delegate: drop a message on internal mail and return at once.
                    # 'self' -> this persona's own back-office agent (same slug); the bus
                    # wakes the CLI agent, which does the real work and replies to mail.
                    _to = (fargs.get("to") or "").strip()
                    _msg = (fargs.get("message") or "").strip()
                    if _interp["on"]:
                        result = "You are in interpreter mode -- do not delegate; just translate."
                    elif _bg_fired[0] and (time.monotonic() - _bg_fired_ts[0]) < 90:
                        # A break-glass alert already notified the family deterministically;
                        # suppress the model\u2019s duplicate emergency delegation (dedup).
                        await _cev("bg: suppressed duplicate send")
                        result = ("The family has already been urgently alerted automatically. Do NOT send another message -- just stay with the caller and keep them calm.")
                    elif not _to or not _msg:
                        result = "[ERROR] send_message needs both 'to' and 'message'"
                    elif VOICE_ACCESS_MODE == "registry":
                        # Family message: deterministic delivery to the NAMED caregiver in
                        # the caller\u2019s family -> their panel inbox + email. No ops/Telegram
                        # hardcode. uid = recipient voice_uid.
                        try:
                            import httpx as _httpx
                            async with _httpx.AsyncClient(timeout=10.0) as c:
                                _fr = await c.post(f"{CORE_API_URL}/api/family/message",
                                                   json={"voice_uid": uid, "to": _to, "text": _msg}, headers=_cp_headers())
                            _fd = _fr.json() if _fr.status_code == 200 else {}
                            if _fd.get("delivered"):
                                _names = ", ".join(_fd.get("to") or []) or _to
                                await _cev("family msg -> " + _names)
                                result = ("Delivered to %s -- it is in their inbox and emailed to "
                                          "them. You may tell the caller briefly it is passed on." % _names)
                            else:
                                await _cev("family msg not delivered")
                                result = ("[ERROR] could not deliver -- there may be no family set "
                                          "up yet. Tell the caller honestly you could not pass it right now.")
                        except Exception as _fe:
                            await _cev("family msg FAILED " + type(_fe).__name__)
                            result = "[ERROR] family message failed: %s" % type(_fe).__name__
                    else:
                        _dest = brin_agent if _to.lower() in ("self", "myself", "me") else _to.lower()
                        try:
                            import httpx as _httpx
                            async with _httpx.AsyncClient(timeout=10.0) as c:
                                _r = await c.post(
                                    f"{CORE_API_URL}/api/messages/send",
                                    headers=_cp_headers({"Remote-User": brin_agent, "Content-Type": "application/json"}),
                                    json={"to": _dest, "body": _msg, "channel": "internal"},
                                )
                            if _r.status_code == 200:
                                await _cev("sent -> " + _dest)
                                try:
                                    _sid = (_r.json() or {}).get("id")
                                    if _sid is not None:
                                        _my_sent_ids.add(_sid)  # don't relay my own delegation back
                                except Exception:
                                    pass
                                result = ("Queued on internal mail to %s. Tell the caller briefly "
                                          "you are on it; the reply comes back to your mail -- do "
                                          "NOT say it is done yet." % _dest)
                            else:
                                await _cev("send FAILED HTTP %s" % _r.status_code)
                                result = "[ERROR] send failed: HTTP %s" % _r.status_code
                        except Exception as _se:
                            await _cev("send FAILED " + type(_se).__name__)
                            result = "[ERROR] send failed: %s" % type(_se).__name__
                elif fname == "check_messages":
                    # HER mailbox, addressed to her by name.
                    #
                    # This used to read the agent's own internal bus -- Remote-User: <slug>,
                    # channel_type "internal" -- a channel nothing in this product has ever
                    # written to. So "мне кто-нибудь писал?" was answered out of a mailbox
                    # that was structurally empty and always would be, and the honest empty
                    # result read to the caller as though what she had sent went nowhere.
                    # Reading it aloud is delivery: she has no screen to check later, so the
                    # moment it is spoken is the moment it arrives, and it is marked then.
                    try:
                        import httpx as _httpx
                        async with _httpx.AsyncClient(timeout=8.0) as c:
                            _r = await c.get(f"{CORE_API_URL}/api/person/messages",
                                             headers=_cp_headers(),
                                             params={"voice_uid": uid, "unread": 1,
                                                     "limit": _MSG_SPEAK_LIMIT})
                            if _r.status_code == 200:
                                _new = [m for m in ((_r.json() or {}).get("messages") or [])
                                        if m.get("id") not in _relayed_ids]
                                await _cev("check: %d new" % len(_new))
                                if _new:
                                    for _m in _new:
                                        _relayed_ids.add(_m.get("id"))
                                        # She asked and got it, so the queued copy of the
                                        # same message must not be read out again next call.
                                        _check_announced("", _by_message_id=_m.get("id"))
                                        try:
                                            await c.post(
                                                f"{CORE_API_URL}/api/person/messages/%s/read" % _m["id"],
                                                json={"voice_uid": uid}, headers=_cp_headers())
                                        except Exception:
                                            pass   # spoken is spoken; a failed mark is not her problem
                                    _lines = ["%s (%s): %s" % (m.get("from") or "your family",
                                                               m.get("when") or "", (m.get("text") or "")[:300])
                                              for m in _new]
                                    _left = int((_r.json() or {}).get("remaining") or 0)
                                    result = ("Messages left for the caller:\n" + "\n".join(_lines) +
                                              "\nRead these out to her now, warmly, one at a time, "
                                              "saying who each one is from. Do not add anything.")
                                    if _left > 0:
                                        result += ("\nThen tell her there are %d more and ask if she wants "
                                                   "them now; call check_messages again only if she says yes."
                                                   % _left)
                                else:
                                    result = ("Nobody has left her anything. Say that plainly and "
                                              "kindly -- do not hint that something might be coming.")
                            else:
                                result = "[ERROR] mailbox HTTP %s" % _r.status_code
                    except Exception as _ce:
                        result = "[ERROR] mailbox check failed: %s" % type(_ce).__name__
                elif fname == "set_voice" and _interp["on"]:
                    result = "You are in interpreter mode -- do not change your voice; just translate."
                elif fname == "set_voice":
                    _vn = (fargs.get("voice_name") or "").strip().lower()
                    _vinfo = VOICES.get(_vn)
                    if _vinfo:
                        try:
                            _np = dict(_p) if isinstance(_p, dict) else {}
                            _np["voice"] = _vinfo["id"]
                            await update_user(uid, preferences=_np)
                            await log_message(session_id, "server", "voice_change", text=_vinfo["id"])
                            await client_ws.send_json({"type": "voice_change", "voice": _vinfo["id"]})
                            result = f"Voice switching to {_vinfo['id']} now -- tell the caller briefly you are switching."
                        except Exception as _ve:
                            result = f"[ERROR] could not switch voice: {_ve}"
                    else:
                        result = "Unknown voice. Valid: Aoede, Kore, Leda, Charon, Fenrir, Puck, Orus."
                elif fname == "list_conversations":
                    try:
                        _convs = await list_conversations(uid, client_tz, 5)
                        # Remember what was read out, so "delete the second one" resolves
                        # against the list she actually heard, not a fresh query.
                        _last_listed[:] = _convs
                        if _convs:
                            _cl = ["number %s | %s | %s | %s | topic: %s" % (
                                c["seq"], c["when"], c["part"], c["time"],
                                c["topic"] or "(no note kept for this one)") for c in _convs]
                            result = ("Her recent conversations, newest first:\n" + "\n".join(_cl) +
                                      "\nRead these out in her language, briefly, with the number of "
                                      "each one. Do NOT invent topics: where it says no note was kept, "
                                      "say plainly you have no note of what that one was about.")
                        else:
                            result = ("There are no conversations on record yet. Tell her that plainly; "
                                      "do not invent any.")
                    except Exception as _le:
                        result = "[ERROR] could not read the conversation list: %s" % type(_le).__name__
                elif fname == "look_through_camera":
                    if _cam_busy[0]:
                        # He asked again while the first picture was still on its way. That
                        # retry is what raced two cameras open on her phone on 2026-07-28.
                        result = ("You are already looking and the picture is still on its way. "
                                  "Wait for it; do not ask for another one.")
                    else:
                        _left = _cam.open()
                        if _left <= 0:
                            _cam.close()
                            result = ("You have looked many times in this call already. Tell her in one "
                                      "short line that you would rather carry on talking for now.")
                        else:
                            _cam_busy[0] = True
                            try:
                                _cam_frame.clear()
                                _cam_fail[0] = ""
                                _cam_req[0] += 1
                                _rid = _cam_req[0]
                                _cam_recent[0] = time.time()
                                await client_ws.send_json({
                                    "type": "camera_request",
                                    "req": _rid,
                                    "closer": bool(fargs.get("closer")),
                                    "light": bool(fargs.get("light"))})
                                await log_message(session_id, "server", "camera_open", text="picture requested")
                                # Hold the answer until the picture is really here. The model
                                # does not speak while a tool is unanswered, which is exactly
                                # the silence this needs.
                                try:
                                    await asyncio.wait_for(_cam_frame.wait(), timeout=9)
                                    if _cam_fail[0]:
                                        _cam.close()
                                        report_fault("a camera picture never arrived",
                                                     "session %s: her phone gave up on the picture (%s)."
                                                     % (session_id[:8], _cam_fail[0]))
                                        result = ("No picture came back from her phone. Say so in one "
                                                  "short line and ask whether she wants to try again. "
                                                  "Do not describe anything: you have not seen it.")
                                    else:
                                        result = ("The picture has arrived. Read any text out verbatim first. "
                                                  "If you cannot read it, say in one short line what is wrong "
                                                  "with it and ask her to try again; do not guess.")
                                except asyncio.TimeoutError:
                                    _cam.close()
                                    report_fault("a camera picture never arrived",
                                                 "session %s asked her phone for a picture and nothing "
                                                 "came back within the timeout." % session_id[:8])
                                    result = ("No picture came back from her phone. Say so in one short "
                                              "line and ask whether she wants to try again. Do not "
                                              "describe anything: you have not seen it.")
                            except Exception as _cme:
                                _cam.close()
                                result = "[ERROR] could not reach her phone to open the camera: %s" % type(_cme).__name__
                            finally:
                                _cam_busy[0] = False
                elif fname == "set_light":
                    _on = bool(fargs.get("on"))
                    _cam_recent[0] = time.time()
                    try:
                        await client_ws.send_json({"type": "camera_light", "on": _on})
                        await log_message(session_id, "server", "camera_light",
                                          text="on" if _on else "off")
                        result = ("Asking her phone to switch the light %s. You will be told "
                                  "whether it actually happened; say nothing about it until "
                                  "then." % ("on" if _on else "off"))
                    except Exception as _le:
                        result = "[ERROR] could not reach her phone: %s" % type(_le).__name__
                elif fname == "end_call":
                    # The agent decided the conversation is over. Let the goodbye it
                    # already said play, then hang up by closing the client socket.
                    await _cev("ending call")
                    async def _end_call_soon():
                        await asyncio.sleep(5)  # let the goodbye finish
                        try:
                            # Tell the client this was an intentional end so it stops
                            # cleanly and does NOT auto-reconnect.
                            await client_ws.send_json({"type": "end_call"})
                        except Exception:
                            pass
                        try:
                            await client_ws.close()
                        except Exception:
                            pass
                    asyncio.create_task(_end_call_soon())
                    result = "Ending the call now. Say a brief warm goodbye if you have not already."
                else:
                    result = f"[ERROR] unknown tool '{fname}'"
                function_responses.append({
                    "id": fc_id, "name": fname, "response": {"result": result[:8000]},
                })
                await log_message(session_id, "server", "tool_response", text=f"{fname}: {result[:500]}")
            if function_responses:
                # Gemini may cancel the tool call (the caller talked over it) before brin
                # finishes. Sending a tool_response for a cancelled id crashes the session
                # with 1011 -- drop those, and skip entirely if all were cancelled.
                live = [fr for fr in function_responses if fr.get("id") not in _cancelled]
                if not live:
                    _ev("tool_response DROPPED (cancelled)")
                    return
                try:
                    await _gsend({"tool_response": {"function_responses": live}}, "tool_response")
                except Exception as e:
                    print(f"[Session {session_id}] tool_response send failed: {e}")

        async def gemini_to_client():
            import re as _re
            try:
                async for msg in gemini_ws:
                    response = json.loads(msg)
                    _rk = next((k for k in ("toolCall", "setupComplete", "goAway") if k in response), None) or ("serverContent" if "serverContent" in response else ",".join(list(response.keys())[:3]))
                    _last["recv"] = _rk
                    if _rk != "serverContent":
                        _ev(f"RECV {_rk}")
                    elif isinstance(response.get("serverContent"), dict):
                        for _lk in ("interrupted", "turnComplete", "generationComplete"):
                            if response["serverContent"].get(_lk):
                                _ev(f"RECV sc.{_lk}")
                                await _flush_user()  # turn boundary -> commit the user's phrase once
                                if _lk in ("turnComplete", "generationComplete"):
                                    _suppress_audio[0] = False
                                if _lk == "interrupted":
                                    _suppress_audio[0] = True
                                    # User barged in: tell the client to drop queued + playing audio.
                                    # Logged loudly: barge-in failures are invisible without this
                                    # (Etap 0 A7 debugging -- the send was silent before).
                                    try:
                                        await client_ws.send_json({"type": "interrupt"})
                                        _ev("barge: interrupt -> client")
                                        await _cev("interrupted: stopping playback")
                                    except Exception as _be:
                                        _ev(f"barge: interrupt send FAILED {type(_be).__name__}")
                                _flushed = ""
                                if _bot_buf:
                                    _flushed = " ".join("".join(_bot_buf).split())  # raw-concat: avoid syllable-split on 2.5 (see _flush_user)
                                    if _flushed and (_rep_mute[0] or _gate_mute[0]):
                                        # Muted: the caller heard none of this. Recording it
                                        # would put words in the transcript she was never
                                        # said, and worse, make them "the last thing said",
                                        # so the next "повтори" would replay a sentence she
                                        # has never heard (#2758).
                                        print(f"[Session {session_id}] (muted, not recorded): {_flushed[:80]}")
                                        _bot_buf.clear()
                                        _flushed = ""
                                    if _flushed:
                                        window_add(uid, BOT_LABEL, _flushed)
                                        session_transcript.append(f"{BOT_LABEL}: {_flushed}")
                                        # stdout too: the assistant side used to live only in
                                        # voice.db, making log reading half-blind (Etap 1 B11)
                                        print(f"[Session {session_id}] Lukas said: {_flushed[:150]}")
                                        _last_said[0] = _flushed
                                        if _ann_pending:
                                            _check_announced(_flushed)
                                        # A question asked twice is a conversation going
                                        # in a circle. We cannot unsay the second one --
                                        # audio streams as it is generated -- but we can
                                        # stop the third and close the topic (#2758).
                                        if "?" in _flushed:
                                            _q = _del_norm(_flushed.split("?")[0])[-80:]
                                            if _q:
                                                _asked_before[_q] = _asked_before.get(_q, 0) + 1
                                                if _asked_before[_q] >= 2:
                                                    try:
                                                        await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": ("[SYSTEM NOTE, do not read aloud: you have now asked this the same question %d times: \"%s\". She has not taken it up, which is an answer. Drop the subject entirely, do not ask it again in any wording, and let her lead.]" % (_asked_before[_q], _flushed.split("?")[0][:90]))}]}], "turn_complete": True}}, "repeat_guard")
                                                    except Exception:
                                                        pass
                                        # One clean assistant line per turn in voice.db
                                        # (was per-fragment for 2.5). Memory/bus join above.
                                        await log_message(session_id, "out", "transcript", text=_flushed)
                                    _bot_buf.clear()
                                if _lk == "turnComplete":
                                    _spoke[0] = False
                                    if (not _interp["on"]) and (os.environ.get("VOICE_GUARD", "on").strip().lower() != "off") and _flushed and not _tool_called_turn[0] and _claims_action(_flushed):
                                        _ev("GUARD false-completion -> forcing send_message")
                                        try:
                                            await log_message(session_id, "server", "guard_force", text=_flushed[:200])
                                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": _GUARD_MSG}]}], "turn_complete": True}}, "guard")
                                        except Exception as _gerr:
                                            print(f"[guard] inject failed: {_gerr}")
                                    _tool_called_turn[0] = False
                                    await _cev("listening")
                                    # Per-turn time refresh: the system prompt's clock is
                                    # fixed at session start, so push the CURRENT time as a
                                    # silent context note before the next user turn -- so
                                    # "what time is it" is answered from now, not call-start.
                                    # Env-gated (VOICE_TIME_REFRESH=off) in case mixing a
                                    # context turn with the live audio stream misbehaves.
                                    if os.environ.get("VOICE_TIME_REFRESH", "off").strip().lower() == "on":
                                        try:
                                            from zoneinfo import ZoneInfo as _ZI
                                            _tz = _ZI(client_tz) if client_tz else timezone.utc
                                            _nowt = datetime.now(_tz).strftime("%Y-%m-%d %H:%M %Z")
                                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[CURRENT TIME (system note, do not read aloud): it is now %s. This is the authoritative current time -- use it, not the time from the start of the call.]" % _nowt}]}], "turn_complete": False}}, "time_update")
                                        except Exception as _terr:
                                            print(f"[time] refresh inject failed: {_terr}")
                                    # Announce any background actions that finished while busy.
                                    await _maybe_flush_actions()
                    if "toolCallCancellation" in response:
                        _ids = response["toolCallCancellation"].get("ids", []) or []
                        _cancelled.update(_ids)
                        _ev(f"CANCELLED {_ids}")
                        continue
                    # Gemini Live tool-call (function calling) -- delegate to Brin and reply.
                    if "toolCall" in response:
                        _tool_called_turn[0] = True
                        await _flush_user()  # user finished -> record their phrase before the tool runs
                        tc = response["toolCall"]
                        function_calls = tc.get("functionCalls", []) or []
                        # Run OFF this loop -- blocking it while brin works drops the
                        # Live session with 1011. The model waits for tool_response,
                        # so there is no double-answer (ADR-018 synchronization).
                        await _cev(f"{_dname} is calling a tool...")
                        asyncio.create_task(_run_tool_calls(function_calls))
                        continue
                    if "serverContent" in response:
                        sc = response["serverContent"]

                        # Gemini audio transcription (user's speech)
                        input_tr = sc.get("inputTranscription", {})
                        if input_tr and input_tr.get("text"):
                            tr_text = input_tr["text"]  # keep raw spacing; 2.5 native-audio encodes word boundaries inside each delta
                            if tr_text:
                                # Accumulate fragments; _flush_user joins them into one
                                # phrase at the utterance boundary (no per-syllable rows).
                                _user_buf.append(tr_text)
                                window_add_syllable(uid, tr_text)

                        # Gemini audio transcription (model's speech)
                        output_tr = sc.get("outputTranscription", {})
                        if output_tr and output_tr.get("text"):
                            tr_text = output_tr["text"]  # keep raw spacing (see input); strip only for tag scan + final join
                            if tr_text:
                                # Detect capability tags Gemini may leak into spoken response
                                await parse_capability_tags(uid, session_id, tr_text.strip())
                                # Strip tags before storing in user-visible transcript
                                clean = strip_control_tags(tr_text)
                                if clean:
                                    _bot_buf.append(clean)
                                # Do NOT log per chunk: 2.5 native-audio streams the
                                # transcript in fragments (syllable by syllable). We buffer in
                                # _bot_buf and write ONE joined row per turn (flush below).

                        parts = sc.get("modelTurn", {}).get("parts", [])
                        for part in parts:
                            if "inlineData" in part:
                                if _suppress_audio[0]:
                                    continue  # barge-in: drop the interrupted turn's audio tail
                                if _gate_mute[0]:
                                    continue  # access gate: model is muted until granted
                                if _rep_mute[0]:
                                    continue  # the client is repeating the previous line
                                if not _spoke[0]:
                                    _spoke[0] = True
                                    _ev("AUDIO out start")  # first byte of this turn: latency anchor
                                    await _cev(f"{_dname} is speaking...")
                                audio_b64 = part["inlineData"]["data"]
                                raw_size = len(audio_b64) * 3 // 4
                                cost["output_bytes"] += raw_size
                                try:
                                    await client_ws.send_json({
                                        "type": "audio_response",
                                        "audio": audio_b64,
                                    })
                                    _last_audio_out[0] = time.monotonic()
                                    _liveness_nudged[0] = False
                                except Exception:
                                    return  # client gone
                            elif "text" in part:
                                thinking = part["text"]
                                conversation_history.setdefault(session_id, []).append(thinking)
                                await log_message(session_id, "out", "thinking", text=thinking)
                                print(f"[Session {session_id}] Thinking: {thinking[:80]}...")
                                # Flush any pending syllables on thinking (model started responding)
                                window_flush_syllables(uid, force=True)
                                # Thinking not forwarded to client (security)
                                # Detect access control
                                if not user.get("verified"):
                                    tl_access = thinking.lower()
                                    granted_signals = ["access:granted", "granted access", "access granted",
                                                       "password correct", "correct password", "verified",
                                                       
                                                       "successfully granted", "granting access"]
                                    denied_signals = ["access:denied", "denied access", "access denied",
                                                      "incorrect password", "wrong password",
                                                      
                                                      "denied due to"]
                                    if any(s in tl_access for s in granted_signals):
                                        await update_user(uid, verified=1)
                                        user["verified"] = 1
                                        await log_message(session_id, "server", "access_granted")
                                        print(f"[Session {session_id}] ACCESS GRANTED")
                                    elif any(s in tl_access for s in denied_signals):
                                        await log_message(session_id, "server", "access_denied")
                                        print(f"[Session {session_id}] ACCESS DENIED")

                                # Detect voice change by keywords
                                tl = thinking.lower()
                                if any(w in tl for w in ["switch", "change", "voice", "goloc", "menja", "golos"]):
                                    for vname, vinfo in VOICES.items():
                                        if vname in tl or vinfo["id"].lower() in tl:
                                            new_prefs = dict(_p) if isinstance(_p, dict) else {}
                                            new_prefs["voice"] = vinfo["id"]
                                            await update_user(uid, preferences=new_prefs)
                                            try:
                                                await client_ws.send_json({"type": "voice_change", "voice": vinfo["id"]})
                                            except Exception:
                                                pass
                                            await log_message(session_id, "server", "voice_change", text=vinfo["id"])
                                            print(f"[Session {session_id}] Voice change: {vinfo['id']}")
                                            break

                                # Detect capability gap tags (two-step protocol)
                                # Tags can appear in thinking OR in spoken transcript (Gemini Native Audio leaks them)
                                await parse_capability_tags(uid, session_id, thinking)
                        if sc.get("turnComplete"):
                            cost["turns"] += 1
                            in_t = cost["input_bytes"] / BYTES_PER_TOKEN_IN
                            out_t = cost["output_bytes"] / BYTES_PER_TOKEN_OUT
                            total = (in_t * INPUT_PRICE + out_t * OUTPUT_PRICE) / 1_000_000
                            try:
                                await client_ws.send_json({
                                    "type": "turn_complete",
                                    "cost": round(total, 6),
                                })
                            except Exception:
                                return  # client gone
            except Exception as e:
                import traceback as _tb
                print(f"[Session {session_id}] Gemini done: {e}")
                _ev(f"GEMINI-CLOSE last_recv={_last['recv']} last_send={_last['send']} err={type(e).__name__}")
                print(_tb.format_exc(), flush=True)

        async def _idle_watch():
            """Keep the call from dying in silence (e.g. while a colleague answer is
            still pending): if the CALLER has been quiet for a while, have the agent ask
            once if there is anything else or whether to wrap up; if still silent after
            that, say a warm goodbye and close. Driven by the caller's activity, not the
            agent's own speech, so the agent's check-in does not reset it."""
            CHECKIN_AFTER = 75.0   # caller silence before the "anything else?" check-in
            CLOSE_AFTER = 75.0     # further silence after the check-in before goodbye
            try:
                while True:
                    await asyncio.sleep(8)
                    # LIVENESS (ledger P2): the caller spoke but heard nothing back ->
                    # one-way audio. Nudge the model to say it is here and ask to repeat
                    # (once per stall), instead of leaving her in silence.
                    _now_lv = time.monotonic()
                    if (not _interp["on"]) and (not _spoke[0]) and (not _liveness_nudged[0]) \
                            and (_now_lv - _last_audio_out[0]) > 18 \
                            and _last_audio_out[0] < _last_user_ts[0] \
                            and (_now_lv - _last_user_ts[0]) < 60:
                        _liveness_nudged[0] = True
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[The caller spoke but has heard nothing back for a while (one-way audio). In their language, warmly and very briefly say you are here and ask them to please repeat. Keep it to one short sentence. Do not read this note aloud.]"}]}], "turn_complete": True}}, "liveness")
                            await _cev("liveness: nudge")
                            print(f"[Session {session_id}] LIVENESS nudge (one-way {int(_now_lv - _last_audio_out[0])}s)")
                        except Exception as _le:
                            print(f"[liveness] nudge failed: {_le}")
                    if _spoke[0]:
                        continue  # agent is mid-speech -> not idle
                    idle = time.monotonic() - _last_user_ts[0]
                    if (not _interp["on"]) and not _checked_in[0] and idle >= CHECKIN_AFTER:
                        _checked_in[0] = True
                        _last_user_ts[0] = time.monotonic()  # full window after the check-in
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[The caller has gone quiet for a bit. Warmly and briefly ask if there is anything else you can help with, or whether you should wrap up the call. In their language. Do not read this note aloud.]"}]}], "turn_complete": True}}, "idle_checkin")
                            await _cev("idle: checking in")
                        except Exception as _ie:
                            print(f"[idle] checkin failed: {_ie}")
                    elif _checked_in[0] and idle >= CLOSE_AFTER:
                        try:
                            await _gsend({"client_content": {"turns": [{"role": "user", "parts": [{"text": "[Still no response. Say a brief, warm goodbye -- they can call back anytime. Do not read this note aloud.]"}]}], "turn_complete": True}}, "idle_bye")
                            await _cev("idle: closing")
                        except Exception:
                            pass
                        await asyncio.sleep(5)  # let the goodbye play, then end the call
                        try:
                            await client_ws.send_json({"type": "end_call"})  # clean stop, no reconnect
                        except Exception:
                            pass
                        try:
                            await client_ws.close()
                        except Exception:
                            pass
                        return
            except asyncio.CancelledError:
                return
            except Exception as _we:
                print(f"[idle] watch error: {_we}")

        async def _relay_watch():
            """Proactively relay a colleague's answer the moment it lands, instead of
            waiting for the caller to ask. Polls this persona's internal inbox; a NEW
            inbound that the agent did not originate itself (a real reply) is queued for
            the agent to speak at the next pause, then dismissed so it is not repeated."""
            # Proactive relay runs on EVERY line (default Alex too), not only persona
            # subdomains: the default front desk delegates, so it needs auto-relay by default.
            _seen = set()       # baseline: inbox that already existed at call start
            _primed = [False]   # do not announce the backlog, only what arrives live
            # HER mailbox, primed BEFORE the first sleep. Priming on the first tick would
            # treat anything arriving in the opening eight seconds as pre-existing and
            # swallow it -- and the greeting has already dealt with the real backlog.
            _mseen = set()
            try:
                async with httpx.AsyncClient(timeout=6.0) as _pc:
                    _pr = await _pc.get(f"{CORE_API_URL}/api/person/messages",
                                        headers=_cp_headers(),
                                        params={"voice_uid": uid, "unread": 1, "limit": 20})
                if _pr.status_code == 200:
                    _mseen |= {m.get("id") for m in ((_pr.json() or {}).get("messages") or [])}
            except Exception as _pe:
                print("[relay] mailbox prime failed: %s" % type(_pe).__name__)
            try:
                while True:
                    await asyncio.sleep(8)
                    # A message her family leaves WHILE she is on the call. The loop below
                    # polls the agent's own bus; this polls hers, which is the one anything
                    # in this product actually writes to (#2927).
                    try:
                        import httpx as _hx2
                        async with _hx2.AsyncClient(timeout=6.0) as _mc:
                            _mr = await _mc.get(f"{CORE_API_URL}/api/person/messages",
                                                headers=_cp_headers(),
                                                params={"voice_uid": uid, "unread": 1, "limit": 10})
                        if _mr.status_code == 200:
                            _mine = [m for m in ((_mr.json() or {}).get("messages") or [])
                                     if m.get("id") not in _mseen and m.get("id") not in _relayed_ids]
                            for _m in _mine:
                                _mseen.add(_m.get("id"))
                            if _mine:
                                # Queued, not marked read: it is delivered when it is
                                # spoken, which the transcript hook decides. A poller that
                                # marks read is the leak that once ate a whole mailbox.
                                for _m in _mine[:_MSG_SPEAK_LIMIT]:
                                    _msg_pending.append({"id": _m.get("id"), "text": _m.get("text") or ""})
                                if len(_mine) <= _MSG_SPEAK_LIMIT:
                                    _action_results.append(
                                        "[A message just arrived for the caller from %s: \"%s\". Tell them now, "
                                        "briefly and warmly, saying who it is from and what it says.]"
                                        % (_mine[0].get("from") or "their family", (_mine[0].get("text") or "")[:300])
                                        if len(_mine) == 1 else
                                        "[%d messages just arrived for the caller: %s. Tell them now, briefly, "
                                        "one line each, saying who each is from.]"
                                        % (len(_mine), "; ".join("%s: \"%s\"" % (m.get("from") or "family",
                                                                                 (m.get("text") or "")[:160])
                                                                 for m in _mine)))
                                else:
                                    _action_results.append(
                                        "[%d new messages just arrived for the caller. Tell them how many "
                                        "there are and ask if they want to hear them now; if yes, call "
                                        "check_messages. Do not read them out unasked.]" % len(_mine))
                                await _maybe_flush_actions()
                    except Exception as _me2:
                        print("[relay] mailbox poll error: %s" % type(_me2).__name__)
                    try:
                        import httpx as _httpx
                        async with _httpx.AsyncClient(timeout=6.0) as c:
                            r = await c.get(f"{CORE_API_URL}/api/messages/inbox",
                                            headers=_cp_headers({"Remote-User": brin_agent}), params={"limit": 12})
                        if r.status_code != 200:
                            continue
                        d = r.json() or {}
                        # A colleague reply = inbound INTERNAL message to me from someone
                        # else, status new OR routed. The router advances a reply to "routed"
                        # within ~1s (before this 8s poll), so the old new_message_ids filter
                        # (status="new" only) missed every answer -> it went out as email
                        # instead of being spoken. Match routed too.
                        def _is_reply(m):
                            return (m.get("direction") == "inbound"
                                    and m.get("channel_type") == "internal"
                                    and (m.get("sender") or "") not in ("", brin_agent)
                                    and m.get("recipient") == brin_agent
                                    and m.get("status") in ("new", "routed"))
                        replies = [m for m in (d.get("conversation") or []) if _is_reply(m)]
                        if not _primed[0]:
                            _seen |= {m.get("id") for m in replies}  # ignore pre-call backlog
                            _primed[0] = True
                            continue
                        queued = False
                        _fresh = []   # colleague replies discovered in THIS poll
                        for m in replies:
                            mid = m.get("id")
                            # A genuine colleague reply is addressed TO me by someone ELSE.
                            # My own outgoing delegation also appears here (sender==me); never
                            # treat that as an answer. No read-state write below: a poller must
                            # never mark read (that was the leak that once ate a whole mailbox).
                            if m.get("sender") == brin_agent or m.get("recipient") != brin_agent:
                                continue
                            if mid in _my_sent_ids or mid in _seen:
                                continue  # already handled
                            _seen.add(mid)
                            content = (m.get("content") or "").strip()
                            if not content:
                                continue
                            _fresh.append((m.get("sender") or "?", content))
                            await _cev("relay <- " + (m.get("sender") or "?"))
                        if _fresh:
                            queued = True
                            if len(_fresh) == 1:
                                _s, _c = _fresh[0]
                                _action_results.append(
                                    "[%s just replied with the answer you were waiting on: \"%s\". "
                                    "Tell the caller now, briefly, in their language. Relay it FAITHFULLY: "
                                    "if it says delivered, say delivered -- do NOT upgrade it to the person "
                                    "having read or confirmed it.]" % (_s, _c[:400]))
                            else:
                                _sum = "; ".join("%s: \"%s\"" % (_s, _c[:160]) for _s, _c in _fresh)
                                _action_results.append(
                                    "[%d colleagues just replied. Give the caller ONE short spoken "
                                    "summary of all of them now, a brief line each, in their language: "
                                    "%s]" % (len(_fresh), _sum))
                        if queued:
                            await _maybe_flush_actions()
                    except Exception as _re:
                        print(f"[relay] poll error: {_re}")
            except asyncio.CancelledError:
                return

        # The two WS pumps own the session lifetime; _idle_watch/_relay_watch are
        # background `while True` loops. Run the watchers as cancellable tasks and
        # ALWAYS cancel them when the session ends, so a watcher cannot leak past the
        # call and keep polling forever (the leaked relay that once ate a whole mailbox).
        _watchers = [asyncio.create_task(_idle_watch()), asyncio.create_task(_relay_watch())]
        try:
            await asyncio.gather(client_to_gemini(), gemini_to_client())
        finally:
            for _w in _watchers:
                _w.cancel()
            await asyncio.gather(*_watchers, return_exceptions=True)

    except Exception as e:
        import traceback
        print(f"[WS] Error: {e}")
        print(f"[WS] Traceback:\n{traceback.format_exc()}")
        if session_id:
            await log_message(session_id, "server", "error", text=str(e)[:500])
        try:
            await client_ws.send_json({"type": "error", "text": f"Connection error: {type(e).__name__}. Please try again."})
        except Exception:
            pass
    finally:
        duration = time.time() - start_time
        # Flush transcript window
        if uid:
            window_flush_syllables(uid, force=True)
            window_dump(uid)
            # Clear stale pending capability_gap (user disconnected before confirming)
            pending_forwards.pop(uid, None)
        print(f"[WS] Finally block: session_id={session_id}, duration={duration:.1f}s, uid={uid}")
        # Telemetry (ledger P9): a structured record of WHY the session ended,
        # and a redial-storm alarm (P1) for repeated sub-15s sessions from one uid.
        try:
            _short = duration < 15
            _rec = {"uid": uid[:8] if uid else "", "duration": round(duration, 1),
                    "close": _close_holder.get("reason", ""), "code": _close_holder.get("code", ""),
                    "ip": (client_ip if "client_ip" in dir() else "?"),
                    "short": _short, "turns": cost.get("turns", 0)}
            print(f"[telemetry] {json.dumps(_rec, ensure_ascii=False)}", flush=True)
            if session_id:
                await log_message(session_id, "server", "session_telemetry", text=json.dumps(_rec, ensure_ascii=False))
            if _short and uid:
                _now_t = time.time()
                _hist = [t for t in _redial_tracker.get(uid, []) if _now_t - t < 300]
                _hist.append(_now_t)
                _redial_tracker[uid] = _hist
                if len(_hist) > 2:
                    print(f"[telemetry] REDIAL-STORM uid={uid[:8]} {len(_hist)} short sessions in 5 min", flush=True)
                    if session_id:
                        await log_message(session_id, "server", "redial_storm",
                                          text=json.dumps({"uid": uid[:8], "count": len(_hist)}))
        except Exception as _te:
            print(f"[telemetry] failed: {_te}")
        if session_id:
            in_t = cost["input_bytes"] / BYTES_PER_TOKEN_IN
            out_t = cost["output_bytes"] / BYTES_PER_TOKEN_OUT
            total_cost = (in_t * INPUT_PRICE + out_t * OUTPUT_PRICE) / 1_000_000
            stats = {
                "duration": round(duration, 1),
                "input_bytes": cost["input_bytes"],
                "output_bytes": cost["output_bytes"],
                "input_tokens": round(in_t, 1),
                "output_tokens": round(out_t, 1),
                "cost": round(total_cost, 6),
                "turns": cost["turns"],
            }
            await end_session(session_id, stats)
            await log_message(session_id, "server", "session_end", text=json.dumps(stats))
            print(f"[Session {session_id}] Ended: {stats['duration']}s, ${stats['cost']:.4f}, {stats['turns']} turns")
            try:
                _ru = ""   # a header never decides whose transcript this is
            except Exception:
                _ru = ""
            # Etap 5 runtime: record EVERY session to cp under the session's voice
            # identity (uid = recipient voice_uid after the registry remap), not only
            # the Authum remote-user path -- so the caregiver dashboard has call data.
            _rec_id = _ru or uid
            if _rec_id and session_transcript:
                try:
                    await record_voice_to_bus(_rec_id, list(session_transcript), session_id, brin_agent)
                except Exception as _e:
                    print(f"[voice-bus] record failed: {_e}")

            # Extract memory from thinking texts + save conversation summary
            thinking_texts = conversation_history.get(session_id, [])
            print(f"[Session {session_id}] Thinking texts: {len(thinking_texts)}, Transcripts: {len(session_transcript)}")
            if (thinking_texts or session_transcript) and stats["turns"] > 0:
                # Signal other sessions to wait
                extraction_event = asyncio.Event()
                pending_extractions[uid] = extraction_event
                print(f"[Session {session_id}] Starting memory extraction...")
                try:
                    await extract_memory_from_session(uid, thinking_texts, session_transcript, session_id)
                    print(f"[Session {session_id}] Memory extraction completed")
                except Exception as me:
                    print(f"[Session {session_id}] Memory extraction error: {me}")
                finally:
                    extraction_event.set()
                    pending_extractions.pop(uid, None)
                conversation_history[session_id] = []
            else:
                print(f"[Session {session_id}] Skipping extraction: texts={len(thinking_texts)}, turns={stats['turns']}")
        else:
            print(f"[WS] No session_id - connection closed before session was created")
        if gemini_ws:
            await gemini_ws.close()
            print(f"[WS] Gemini WebSocket closed")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
