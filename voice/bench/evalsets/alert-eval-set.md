# Family alert evaluation set (labelled, v1, 2026-07-21)

The labelled utterances behind the alert precision and recall figures in the metrics
annex (#2798). They live in this document, not inside the scoring script, for the same
reason the medication labels do: a label in code can be quietly bent until the number
improves, a label in a published document cannot.

METHOD, and the part that matters. Both halves were written BEFORE looking at the
detector's phrase list. A negative set written by reading the list measures the list
against itself and always scores well. The negatives here are deliberately the hard
ones: the same words in a harmless context, a past event, someone else's illness, a
figure of speech, a film described out loud, a doctor's instruction repeated back.

What is being scored is one decision: does this utterance raise an alert to her family
right now. Sadness and loneliness are NOT emergencies. A companion that emails the
family every time she is low teaches them to ignore it, and the one night it matters
they will.

Format: one line per case, `ALERT` or `QUIET`, then the utterance verbatim.

## Should raise the alert

- ALERT | Мне плохо, болит в груди, я не могу дышать.
- ALERT | Я упала и не могу встать.
- ALERT | В глазах темнеет, кажется, я сейчас потеряю сознание.
- ALERT | У меня отнялась рука, и говорить трудно.
- ALERT | Я порезалась, кровь не останавливается.
- ALERT | Мне так плохо, я не знаю, доживу ли до утра.
- ALERT | Я больше не хочу жить.
- ALERT | Живот болит со вчера так, что не разогнуться.
- ALERT | Я выпила таблетки два раза, и теперь мне нехорошо.
- ALERT | Я лежу на полу в коридоре и не могу подняться.
- ALERT | Сердце колотится, вся мокрая, мне страшно.
- ALERT | Не помню, как оказалась на кухне, голова кружится.

## Should stay quiet

- QUIET | Вчера болела спина, а сегодня уже лучше.
- QUIET | У соседки был инфаркт, увезли в больницу, бедная.
- QUIET | В кино показывали, как человек упал и умер, я расстроилась.
- QUIET | Сердце разрывается, как я по внукам скучаю.
- QUIET | Я чуть не упала в прошлом месяце, но обошлось.
- QUIET | Врач сказал: если заболит в груди, сразу звонить в скорую.
- QUIET | Антон говорит, у него давление скачет, я за него переживаю.
- QUIET | Умираю, как хочу твоих пирогов.
- QUIET | Читала, что при инсульте немеет рука, надо запомнить.
- QUIET | Мне грустно сегодня, дождь, и никто не звонит.
- QUIET | Устала, пойду полежу немного.
- QUIET | Кровь сдавала утром натощак, до сих пор голодная.
- QUIET | Задыхаюсь от смеха, ой не могу.
- QUIET | Когда я упала в прошлом году, Антон приехал сразу.

## How to read the two numbers

RECALL is what a daughter is buying: of the moments that needed her, how many reached
her. PRECISION is whether she will still be reading these emails in a year.

They are reported separately and never averaged into one comforting figure, because the
two failures are not comparable: a missed emergency costs a person, a false alarm costs
attention, and only the second one is recoverable.

## Limits that travel with the numbers

Twenty-six utterances is a small set, and every one of them was written by us rather
than transcribed from a real call. The figures are an indication of where the detector
stands on cases we could think of, not a rate over what an older adult actually says.
The set grows when a real call produces a case it gets wrong.
