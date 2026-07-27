#!/usr/bin/env python3
"""Acceptance criteria for announce delivery. Runs INSIDE the voice container.

WHY THIS FILE EXISTS: a message left by the family was spent the moment it was placed
in the system prompt, whether or not the model ever said it. On a live call Lukas
greeted the caller by name, never mentioned the message, and the queue entry was gone
-- had he not thought to ask, his family's message would have been lost in silence
(#2925). Delivery is now decided by what was actually spoken, and spoken_match is what
decides it, so it is the thing worth pinning down.

Every case below is a real line or a plausible paraphrase, not a string built to pass.
"""
import sys

sys.path.insert(0, "/app/backend")
sys.path.insert(0, "/app")
import main  # noqa: E402

_fails = []


def rec(cid, ok, detail=""):
    if not ok:
        _fails.append(cid)
    print("%s\t%s\t%s" % ("PASS" if ok else "FAIL", cid, detail), flush=True)


ANN = "Я заказал тебе пояс для плавания"

DELIVERED = [
    "Дима просил передать, что он заказал тебе пояс для плавания.",
    "Николай, Дима заказал вам пояс для плавания, просил передать.",
    "Кстати, вам заказали пояс для плавания — это Дима.",
    "Дима передаёт: пояс для плавания уже заказан.",
]

NOT_DELIVERED = [
    "Николай, здравствуйте! Рад слышать вас. Как дела?",       # the line that lost it
    "Вас зовут Николай. Я запомнил. Хотите что-то ещё обсудить?",
    "Хорошо, я передам это вашей семье.",
    "Да, есть сообщение.",                                      # announces it without saying it
    "Дима просил кое-что передать.",                            # ditto
    "",
]


def main_():
    missed = [l for l in DELIVERED if not main.spoken_match(ANN, l)]
    rec("AN1", not missed,
        "a message said in the model's own words counts as delivered (%d/%d)"
        % (len(DELIVERED) - len(missed), len(DELIVERED)))

    false = [l for l in NOT_DELIVERED if main.spoken_match(ANN, l)]
    rec("AN2", not false,
        "an ordinary greeting never spends the message (%d false matches)" % len(false))

    rec("AN3", not main.spoken_match(ANN, "Да, есть сообщение."),
        "saying a message EXISTS is not saying it")

    rec("AN4", not main.spoken_match(ANN, "Нина просила передать, что она записалась к врачу"),
        "a different message does not spend this one")

    rec("AN5", not main.spoken_match("привет", "привет"),
        "an announce too short to be distinctive is never auto-spent")

    # The failure direction matters more than the accuracy. A miss repeats the message
    # next call; a false match loses it. If the threshold is ever loosened, this is the
    # check that should stop it.
    partial = "Дима что-то говорил про плавание"
    rec("AN6", not main.spoken_match(ANN, partial),
        "a vague half-mention does not count as delivery (%r)" % partial)

    print("\n%d checked, %d failed%s" % (6, len(_fails),
                                         (": " + ", ".join(_fails)) if _fails else ""), flush=True)
    return 1 if _fails else 0


sys.exit(main_())
