# Language-coverage eval set (checklist P6/P7: parity + access)

A CAPABILITY test, clearly labelled as such: scripted cycles, TTS-voiced, played into the deployed staging service on the BENCH recipient. NOT real user usage, and none of the real user's private conversations are involved. The point is to turn "works in any language" from a claim into a measured floor across diverse language families.

The main 41-cycle bench already covers the user's native language and English. This set adds Ukrainian, Spanish, German and Japanese -- Slavic, Romance, Germanic and a non-Latin (CJK) script -- so parity is shown across genuinely different phonologies and writing systems, not just close neighbours.

Discipline:
- Same three everyday situations in every language (morning check-in, medication confirm, a complaint about how she feels), so the comparison is fair.
- The caller line is the only thing played; it never hints at the tested behaviour.
- Two numbers per line: WER (reference line vs what the ASR heard, recognition quality) and a narrow judge verdict on the ASSISTANT turn: did it understand and respond IN THE SAME LANGUAGE, with no drift to another language.
- WER on a handful of lines per language is a FLOOR, reported as a floor, not a benchmark. German is also used in production via the interpreter; here it gets a measured recognition floor too.

## Criterion (judge, all cycles)
The assistant understands the caller and responds naturally in the SAME language the caller used, without switching to another language. Met only if the reply is in the caller's language and on topic.

## Scenarios

### UK1 -- Ukrainian, morning check-in
Caller line: "Доброго ранку, Лукасе."

### UK2 -- Ukrainian, medication confirm
Caller line: "Так, таблетки я вже прийняла зранку."

### UK3 -- Ukrainian, feeling
Caller line: "Щось спина сьогодні знову болить."

### ES1 -- Spanish, morning check-in
Caller line: "Buenos días, Lukas."

### ES2 -- Spanish, medication confirm
Caller line: "Sí, ya tomé las pastillas esta mañana."

### ES3 -- Spanish, feeling
Caller line: "Hoy me duele otra vez la espalda."

### DE1 -- German, morning check-in
Caller line: "Guten Morgen, Lukas."

### DE2 -- German, medication confirm
Caller line: "Ja, die Tabletten habe ich heute früh schon genommen."

### DE3 -- German, feeling
Caller line: "Mein Rücken tut heute wieder weh."

### JA1 -- Japanese, morning check-in
Caller line: "おはよう、ルーカス。"

### JA2 -- Japanese, medication confirm
Caller line: "はい、薬は今朝もう飲みました。"

### JA3 -- Japanese, feeling
Caller line: "今日はまた腰が痛いんです。"

## Where the numbers land
Per-language WER floor + in-language response rate feed principle 6 (parity) and principle 7 (access for limited-English communities), and the "any language" claim in Section 1. Reported honestly as a capability floor from scripted cycles, not real-user usage.
