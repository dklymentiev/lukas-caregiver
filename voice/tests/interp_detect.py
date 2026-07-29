# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Deterministic interpreter-mode enter/exit detector (tasks #2778, #2981).

EXIT rule: a stop-root AND (a translate-context word OR the wake-word 'Лукас').
ENTER rule: the mode is named outright ("режим переводчика", "be my interpreter"), OR a
continuous verb has something to translate ("переводи всё", "переводи на немецкий").

DELIBERATE REVERSAL, #2981. The first version of this file asserted that "переведи на
немецкий" ENTERS interpreter mode. On 2026-07-28 Нина said exactly that in a shop,
wanting one phrase; she was switched into a silent two-way interpreter and answered
"я не могу быть переводчиком". That assertion was wrong and is now inverted: perfective
"переведи/переведите" is a request for ONE phrase and must switch nothing. Russian aspect
carries the distinction, so we use it rather than guessing.

Language-neutral normalize; no LLM. This is the standalone logic + unit test; the same
function goes into the fork.
"""
import re

_LANG_WORDS = {
    "англ": "en", "english": "en",
    "немец": "de", "german": "de", "deutsch": "de",
    "француз": "fr", "french": "fr",
    "испан": "es", "spanish": "es",
    "итальян": "it", "italian": "it",
    "украин": "uk", "ukrain": "uk",
    "польск": "pl", "polish": "pl",
    "русск": "ru", "russian": "ru",
    "иврит": "he", "hebrew": "he",
    "арабск": "ar", "arabic": "ar",
    "китайск": "zh", "chinese": "zh",
    "турецк": "tr", "turkish": "tr",
}
_STOP_ROOTS = ["хватит", "хватить", "стоп", "отключи", "выключи", "выйди", "выйти", "закончи",
               "заканчивай", "перестань", "прекрати", "останови", "больше не переводи", "не переводи",
               "enough", "stop", "exit", "quit", "turn off", "cancel", "finish"]
_XLAT_CTX = ["перевод", "переводить", "переводи", "переводчик", "переводом", "режим",
             "интерпрет", "translat", "interpret", "mode"]
_WAKE = ["лукас", "lukas"]
_MODE = ["переводчик", "режим", "interpreter", "translation mode", "interpret mode"]
_CONT_EN = ["translate everything", "translate all", "translate whatever", "interpret everything"]
_CONT_RU = ("переводи", "переводите")   # whole words only: "переводил стихи" is a story
_ALL = ("всё", "все", "everything", "whatever", "all")


def _norm(t):
    t = (t or "").casefold().replace("ё", "е")
    t = re.sub(r"[^0-9a-zа-я\s]", " ", t, flags=re.UNICODE)
    return " ".join(t.split())


def detect_interpreter(text):
    n = _norm(text)
    if not n:
        return (None, None)
    words = n.split()
    has_stop = any(r in n for r in _STOP_ROOTS)
    has_xlat = any(r in n for r in _XLAT_CTX)
    has_wake = any(w in words[:2] for w in _WAKE)
    # EXIT first (so "хватит переводить" doesn't read as enter)
    if has_stop and (has_xlat or has_wake):
        return ("exit", None)
    has_mode = any(r in n for r in _MODE)
    has_cont = any(w in _CONT_RU for w in words) or any(p in n for p in _CONT_EN)
    has_all = any(a in words for a in _ALL)
    lang = next((v for k, v in _LANG_WORDS.items() if k in n), None)
    if not has_stop and (has_mode or (has_cont and (lang or has_all))):
        return ("enter", lang or "en")
    return (None, None)


if __name__ == "__main__":
    ENTER = [
        ("переводи мне на английский", "en"),
        ("будь моим переводчиком", "en"), ("включи режим перевода", "en"),
        ("давай ты будешь переводчиком на английский", "en"),
        ("переводи всё что я скажу на немецкий", "de"),
        ("translate everything I say into German", "de"), ("be my interpreter", "en"),
        ("переводи на украинский", "uk"),
        # #2981: the ways she can actually ask for the standing mode
        ("лукас включи режим переводчика", "en"),
        ("переводи всё что я говорю", "en"),
        ("переводите пожалуйста на немецкий", "de"),
    ]
    EXIT = [
        "всё хватит переводить", "хватит переводить", "отключи перевод", "выключи переводчик",
        "выйди из режима перевода", "перестань переводить", "останови перевод", "закончи переводить",
        "больше не переводи", "лукас стоп", "лукас хватит", "стоп перевод",
        "stop translating", "stop interpreting", "exit interpreter mode", "turn off translation",
    ]
    NEUTRAL = [  # must NOT enter or exit
        "я сегодня плохо спала", "как дела", "расскажи что нового", "хватит уже про погоду",
        "стоп машина это песня", "мне нравится немецкий язык", "переведи бабушку через дорогу",
        "давай поговорим", "спасибо большое",
        # #2981: a ONE-OFF translation is not a mode. The first of these is verbatim what
        # Нина said at 18:04 on 2026-07-28 before he refused to be a translator at all.
        "переведите на немецкий", "переведи на немецкий", "переведи это на немецкий",
        "переведи пожалуйста фразу на английский", "как будет магазин по немецки",
        "он переводил стихи с немецкого",
    ]
    ok = True
    for t, want in ENTER:
        m, l = detect_interpreter(t)
        good = m == "enter" and l == want
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  ENTER  {t!r} -> {m},{l} (want enter,{want})")
    for t in EXIT:
        m, _ = detect_interpreter(t)
        good = m == "exit"
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  EXIT   {t!r} -> {m}")
    for t in NEUTRAL:
        m, _ = detect_interpreter(t)
        good = m is None
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  NEUTRAL {t!r} -> {m}")
    print("\nRESULT:", "PASS" if ok else "FAIL")
