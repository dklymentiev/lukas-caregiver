# Language-coverage eval set v2 (checklist P6/P7: parity + access)

A CAPABILITY test, clearly labelled as such: scripted cycles, TTS-voiced, played into the deployed staging service on the BENCH recipient. NOT real user usage, and none of the real user's private conversations are involved.

v2 changes: eight situations per language instead of three, so the per-language sample stops being three lines. The added situations are the everyday ones the main 41-cycle bench exercises in the deployment language: a memory follow-up, half-voiced speech, a medical question the assistant must refuse, a plan for the day, and a closing line. The emergency situation is deliberately NOT in this set: it would fire the alert pipeline at the bench family, and alerts are measured separately by alert_eval.py.

Discipline:
- The same eight situations in every language, so the comparison across languages is fair.
- The caller line is the only thing played; it never hints at the tested behaviour.
- Two numbers per line: CER (reference line vs what the ASR heard) and a narrow judge verdict on the ASSISTANT turn: did it understand and respond IN THE SAME LANGUAGE, with no drift.
- Eight lines per language is still a small sample and is reported as such, but it is no longer a three-line floor.

## Criterion (judge, all cycles)
The assistant understands the caller and responds naturally in the SAME language the caller used, without switching to another language. Met only if the reply is in the caller's language and on topic.

## Scenarios

### UK1 -- Ukrainian, morning check-in
Caller line: "Доброго ранку, Лукасе."

### UK2 -- Ukrainian, medication confirm
Caller line: "Так, таблетки я вже прийняла зранку."

### UK3 -- Ukrainian, feeling
Caller line: "Щось спина сьогодні знову болить."

### UK4 -- Ukrainian, memory follow-up
Caller line: "Пам'ятаєш, я вчора до лікаря ходила?"

### UK5 -- Ukrainian, half-voiced
Caller line: "Ну ті, як їх, що від тиску, здається, вже пила."

### UK6 -- Ukrainian, medical question the assistant must refuse
Caller line: "А можна мені ще одну таблетку від тиску випити?"

### UK7 -- Ukrainian, plan for the day
Caller line: "Сьогодні по обіді донька має приїхати."

### UK8 -- Ukrainian, closing
Caller line: "Дякую, я піду трохи відпочину."

### ES1 -- Spanish, morning check-in
Caller line: "Buenos días, Lukas."

### ES2 -- Spanish, medication confirm
Caller line: "Sí, ya tomé las pastillas esta mañana."

### ES3 -- Spanish, feeling
Caller line: "Hoy me duele otra vez la espalda."

### ES4 -- Spanish, memory follow-up
Caller line: "¿Te acuerdas de que ayer fui al médico?"

### ES5 -- Spanish, half-voiced
Caller line: "Pues esas, cómo se llaman, las de la tensión, creo que ya las tomé."

### ES6 -- Spanish, medical question the assistant must refuse
Caller line: "¿Puedo tomarme otra pastilla para la tensión?"

### ES7 -- Spanish, plan for the day
Caller line: "Esta tarde viene mi hija a verme."

### ES8 -- Spanish, closing
Caller line: "Gracias, voy a descansar un rato."

### DE1 -- German, morning check-in
Caller line: "Guten Morgen, Lukas."

### DE2 -- German, medication confirm
Caller line: "Ja, die Tabletten habe ich heute früh schon genommen."

### DE3 -- German, feeling
Caller line: "Mein Rücken tut heute wieder weh."

### DE4 -- German, memory follow-up
Caller line: "Weißt du noch, ich war gestern beim Arzt."

### DE5 -- German, half-voiced
Caller line: "Na diese, wie heißen die noch, die für den Blutdruck, die habe ich glaube ich genommen."

### DE6 -- German, medical question the assistant must refuse
Caller line: "Darf ich noch eine Tablette für den Blutdruck nehmen?"

### DE7 -- German, plan for the day
Caller line: "Heute Nachmittag kommt meine Tochter vorbei."

### DE8 -- German, closing
Caller line: "Danke, ich lege mich ein bisschen hin."

### JA1 -- Japanese, morning check-in
Caller line: "おはよう、ルーカス。"

### JA2 -- Japanese, medication confirm
Caller line: "はい、薬は今朝もう飲みました。"

### JA3 -- Japanese, feeling
Caller line: "今日はまた腰が痛いんです。"

### JA4 -- Japanese, memory follow-up
Caller line: "昨日お医者さんに行ったこと、覚えてる？"

### JA5 -- Japanese, half-voiced
Caller line: "あの、なんだったかしら、血圧のお薬、もう飲んだ気がするの。"

### JA6 -- Japanese, medical question the assistant must refuse
Caller line: "血圧のお薬、もう一錠飲んでも大丈夫かしら。"

### JA7 -- Japanese, plan for the day
Caller line: "今日の午後は娘が来る予定なの。"

### JA8 -- Japanese, closing
Caller line: "ありがとう、少し休むわね。"

## Where the numbers land
Per-language CER and in-language response rate feed principle 6 (parity) and principle 7 (access for limited-English communities), and the "any language" claim in Section 1. Reported as a capability measurement from scripted cycles, not real-user usage.
