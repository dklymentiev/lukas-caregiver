# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

"""Deterministic interpreter-mode enter/exit detector (task #2778).
EXIT rule: a stop-root AND (a translate-context word OR the wake-word 'Лукас').
ENTER rule: an enter-root AND (a target-language word OR переводчик/режим), extract lang.
Language-neutral normalize; no LLM. This is the standalone logic + unit test;
the same function goes into the fork."""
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
_ENTER_ROOTS = ["переводи", "переведи", "перевод", "переводчик", "translate", "interpret"]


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
    # ENTER: needs a translate intent + (a language OR переводчик/режим)
    has_enter = any(r in n for r in _ENTER_ROOTS)
    lang = next((v for k, v in _LANG_WORDS.items() if k in n), None)
    if has_enter and not has_stop and (lang or "переводчик" in n or "режим" in n or "translate" in n or "interpret" in n):
        return ("enter", lang or "en")
    return (None, None)


if __name__ == "__main__":
    ENTER = [
        ("переводи мне на английский", "en"), ("переведи на немецкий", "de"),
        ("будь моим переводчиком", "en"), ("включи режим перевода", "en"),
        ("давай ты будешь переводчиком на английский", "en"),
        ("переводи всё что я скажу на немецкий", "de"),
        ("translate everything I say into German", "de"), ("be my interpreter", "en"),
        ("переводи на украинский", "uk"),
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
