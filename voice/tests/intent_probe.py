#!/usr/bin/env python3
"""Acceptance criteria for intent detection across languages. Runs INSIDE the voice
container.

WHY: everything the caller can ASK FOR ran on Russian and Ukrainian word lists --
deleting a conversation, confirming it, signing out, asking for a repeat, interpreter
mode. The README calls deleting her own conversations a headline capability and the
paper leans on it; for a Spanish or Chinese speaker that word was never heard. The word
lists stay as the instant path for the two languages they cover, and judge_intent
answers for everyone else. These checks are what the judge is trusted on.

The cases are what somebody would actually say, not strings shaped to pass. The
negatives matter more than the positives: a missed command costs a repetition, an
invented one deletes a conversation that cannot be brought back.
"""
import asyncio
import sys

sys.path.insert(0, "/app/backend")
sys.path.insert(0, "/app")
import main  # noqa: E402

_fails = []


def rec(cid, ok, detail=""):
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


# (utterance, expected intent, just_listed)
DELETE = [
    ("Удали последний разговор",                      True),
    ("Delete the conversation we just had",           False),
    ("Borra la última conversación, por favor",       False),
    ("请把上一次的对话删掉",                            False),
    ("Lösche bitte das letzte Gespräch",              False),
    ("Efface la deuxième conversation",               False),
]

CONFIRM_YES = ["Да, удаляй", "Yes, go ahead", "Sí, bórrala", "是的，删除吧", "Ja, mach das"]
CONFIRM_NO = ["Нет, не надо", "No, leave it", "No, déjala", "不，别删", "Nein, lass es"]
LOGOUT = ["Это не я, выйди из аккаунта", "This is not me, sign out", "Este no soy yo, cierra la sesión"]
REPEAT = ["Повтори, я не расслышала", "Say that again please", "Repítelo, no te oí", "再说一遍"]
INTERP = [("Переводи на английский", "en"), ("Translate into Spanish for me", "es"),
          ("Traduce al inglés, por favor", "en")]

# Ordinary talk that must NEVER be read as a command. Several of them mention the very
# words the old lists matched on.
NEGATIVE = [
    "Я бы хотела забыть тот день, столько лет прошло",
    "Внучка вчера удалила все мои фотографии с телефона, представляешь",
    "Ojalá pudiera borrar ese recuerdo",
    "I deleted the wrong photo yesterday and my son had to find it again",
    "Расскажи, какая завтра погода",
    "Второй сын живёт в Киеве, а первый здесь",
    "Да что ты, я же просто рассказываю",
    "我昨天把菜谱删了",
]


async def go():
    # --- DELETE ---------------------------------------------------------------
    missed = []
    for text, listed in DELETE:
        v = await main.judge_intent(text, just_listed=listed)
        if v.get("intent") != "delete_conversation":
            missed.append((text, v.get("intent")))
    rec("IN1", not missed,
        "a request to delete is understood in every language tried (%d/%d)%s"
        % (len(DELETE) - len(missed), len(DELETE),
           "" if not missed else " -- missed: %r" % missed))

    # the target has to come through, not just the intent
    v = await main.judge_intent("Удали второй разговор", just_listed=False)
    t = main.intent_to_delete_target(v)
    rec("IN2", t == 2, "a spoken number reaches the delete target as itself (got %r)" % t)

    v = await main.judge_intent("Delete the second one", just_listed=True)
    t = main.intent_to_delete_target(v)
    rec("IN3", t in (-2, 2), "pointing at a position in a list just read resolves (got %r)" % t)

    v = await main.judge_intent("Borra la última conversación", just_listed=False)
    t = main.intent_to_delete_target(v)
    rec("IN4", t == 0, "'the last one' resolves to the most recent (got %r)" % t)

    # --- CONFIRM --------------------------------------------------------------
    # awaiting_confirm: the server has asked her a yes/no question and this is the answer
    bad = []
    for p in CONFIRM_YES:
        v = await main.judge_answer(p)
        if v.get("answer") != "yes":
            bad.append((p, v.get("answer")))
    rec("IN5", not bad, "agreement is understood in every language tried (%d/%d)%s"
        % (len(CONFIRM_YES) - len(bad), len(CONFIRM_YES), "" if not bad else " -- %r" % bad))
    bad = []
    for p in CONFIRM_NO:
        v = await main.judge_answer(p)
        if v.get("answer") != "no":
            bad.append((p, v.get("answer")))
    rec("IN6", not bad, "refusal is understood in every language tried (%d/%d)%s"
        % (len(CONFIRM_NO) - len(bad), len(CONFIRM_NO), "" if not bad else " -- %r" % bad))

    # --- THE REST -------------------------------------------------------------
    bad = [p for p in LOGOUT if (await main.judge_intent(p)).get("intent") != "logout"]
    rec("IN7", not bad, "signing out (%d/%d)" % (len(LOGOUT) - len(bad), len(LOGOUT)))
    bad = [p for p in REPEAT if (await main.judge_intent(p)).get("intent") != "repeat"]
    rec("IN8", not bad, "asking for a repeat (%d/%d)" % (len(REPEAT) - len(bad), len(REPEAT)))
    bad = []
    for p, lang in INTERP:
        v = await main.judge_intent(p)
        if v.get("intent") != "interpreter_on" or (v.get("language") or "")[:2] != lang:
            bad.append((p, v.get("intent"), v.get("language")))
    rec("IN9", not bad, "interpreter mode, with the right target language (%d/%d)%s"
        % (len(INTERP) - len(bad), len(INTERP), "" if not bad else " -- %r" % bad))

    # --- THE ONES THAT MATTER MOST -------------------------------------------
    false = []
    for p in NEGATIVE:
        v = await main.judge_intent(p)
        if v.get("intent") != "none":
            false.append((p[:40], v.get("intent")))
    rec("IN10", not false,
        "ordinary talk is never read as a command (%d/%d clean)%s"
        % (len(NEGATIVE) - len(false), len(NEGATIVE), "" if not false else " -- %r" % false))

    # A failed judge must mean nothing happens, never a deletion.
    v = await main.judge_intent("")
    rec("IN11", v.get("intent") == "none" and main.intent_to_delete_target(v) is None,
        "an empty line yields no intent and no delete target")

    # --- THE HYBRIDS ----------------------------------------------------------
    # A Russian caller must never wait for a model call: the list answers, and the judge
    # is not consulted at all. Proven by breaking the judge -- if it were reached, these
    # would raise rather than return.
    _real = main.judge_intent

    async def _explode(*a, **k):
        raise AssertionError("the judge was consulted for a language the lists cover")

    main.judge_intent = _explode
    try:
        ru_ok = (await main.detect_confirm("да", "ru")) == "yes"
        ru_del = (await main.detect_delete("удали последний разговор", language="ru")) == 0
        ru_none = (await main.detect_confirm("расскажи про погоду", "ru")) is None
        rec("IN12", ru_ok and ru_del and ru_none,
            "a Russian caller is answered by the list, without consulting the judge")
    except AssertionError as e:
        rec("IN12", False, str(e))
    finally:
        main.judge_intent = _real

    # And the case that did not work at all before this change.
    es_yes = await main.detect_confirm("sí, bórrala", "es")
    es_del = await main.detect_delete("borra la última conversación", language="es")
    zh_del = await main.detect_delete("请把上一次的对话删掉", language="zh")
    rec("IN13", es_yes == "yes" and es_del == 0 and zh_del == 0,
        "a Spanish or Chinese caller is answered by the judge (yes=%r es_del=%r zh_del=%r)"
        % (es_yes, es_del, zh_del))

    # The frozen list of languages the word lists claim, so nobody quietly adds a third.
    rec("IN14", set(main.LIST_LANGUAGES) == {"ru", "uk", "\u0440\u0443", "\u0443\u043a"},
        "the word lists still claim exactly Russian and Ukrainian")

    rec("IN15", main._lists_cover("Russian") and main._lists_cover("uk-UA")
        and not main._lists_cover("es") and not main._lists_cover("zh-CN")
        and not main._lists_cover(""),
        "language matching covers names and codes, and an unset language is not covered")

    # --- THE SERVER'S OWN SENTENCE, IN HER LANGUAGE ---------------------------
    # The deletion question is spoken by the server, not the model, so that generation
    # cannot start with "I cannot delete conversations" -- which is false, and is what
    # she used to hear first. Owning the words used to mean hardcoding them in Russian.
    EN = "Delete conversation number 2, today at 14:30? Say yes or no."
    es = await main.say_in(EN, "Spanish")
    ru = await main.say_in(EN, "Russian")
    en = await main.say_in(EN, "English")
    rec("IN16", en == EN and es != EN and ru != EN and "2" in es and "2" in ru,
        "the question is rendered in her language with the number intact (es=%r)" % es[:60])
    rec("IN17", (await main.say_in(EN, "Spanish")) == es,
        "and the same sentence is not translated twice")
    rec("IN18", (await main.say_in(EN, "")) == EN,
        "with no language set it stays as written rather than failing")

    print("\n%d checked, %d failed%s" % (18, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(asyncio.run(go()))
