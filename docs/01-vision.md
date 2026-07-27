# 01 — Vision

## The problem

Around 63 million people in the United States care for an adult or child with a serious health
condition or disability, up nearly half since 2015 (AARP / National Alliance for Caregiving,
*Caregiving in the US 2025*). A large share of that care happens at a distance, by phone. The
recurring question is small and constant: did she eat, did she take her medication, is she all
right today.

Most tools answering that question ask the older adult to adopt something new — a tablet, a robot,
an app, a wearable. Where states have deployed such tools the demand exceeds the supply: New York
distributed the ElliQ companion to over 800 older adults and the programme has a waitlist.

Two groups are served worse than average by everything on that list.

**People with little or no sight.** A visual interface does not work for them. A phone's built-in
assistant is not the answer either: you have to understand what is on the screen, select the right
item, and respond to visual prompts. When she gets stuck inside the phone, family in another city
cannot help.

**People with limited English**, in any language. Not a translation feature bolted on, but a
companion that simply speaks their language by default.

## The idea

One button in the middle of the page. She presses it and talks. Nothing to set up, no menu to find
by sight, no interface to read, no app store. Her family sets her up, including her language.

Behind that button, a loop that keeps the family informed without turning them into operators of
yet another dashboard: a daily digest by email, an alert when a conversation signals an emergency,
a panel when they want to look, and an approval decision when a new device tries to connect as
her.

## Who it is for

| Audience | What they get |
|---|---|
| An older adult who is blind or low-vision | A companion she can operate herself, with no screen literacy required |
| An older adult with limited English | A companion that speaks her language as the default, not as a mode |
| A family caregiver at a distance | Passive awareness by email; an alert when it matters; no new daily task |
| A small organisation serving either group | A self-hosted deployment with no per-seat licence |

## What we believe

**A companion should point at her people, not replace them.** When she misses someone or has news
they would enjoy, the first suggestion is that she tell them herself. If she says the companion is
the only one she talks to, it does not settle into that role.

**A language model should not hold the keys.** Access, alerting and deletion are decided by code,
not by a conversation. A persuasive sentence spoken into a microphone should not be able to grant
anything.

**Memory should be typed, not transcribed.** A few facts with rules attached — acute items
returned to once, chronic ones kept as context and not re-asked, preferences applied silently —
are more useful and far less invasive than a stored transcript.

**Measurement belongs in the repository.** Labelled sets are published, every figure carries its
sample size, and misses are printed verbatim. A metric that hides which three sentences it missed
is worse than no metric.

## Non-goals

- Not a medical device. It does not diagnose and will not explain a medical term; it sends her to
  her doctor or offers to ask her family.
- Not a monitoring system. There is no camera, no wearable, no passive listening. Every
  conversation starts with her pressing the button.
- Not a replacement for human contact. See above.
- Not a telephone service. There is no carrier path today, and the documentation says so
  everywhere it matters.

## Success, stated so it can fail

- She can operate it alone, with no sighted help, on a phone she already owns.
- The family hears about an emergency, and does not hear about a neighbour's heart attack.
- The family's total time cost stays near a couple of minutes a day and produces no new task.
- A family's entire data can be exported in one command and erased by deleting a file.
- Cost per family per month stays well below one paid caregiver-hour.

The first, second and fifth are demonstrated in the reference deployment. The third has not been
measured over a pilot week and is not claimed. See `04-roadmap.md`.
