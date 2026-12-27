# Eval report

Method: each chat runs through the real agent and database with a fake TMS. A chat is correct only if the right thing was written, once, with the right date, slot and address, and the reply was in the right language. Run it: `python evals/run_eval.py rules`.

| Test | Correct | Note |
|---|---|---|
| 40 new messages, AI on, first run | **40 / 40** | AI read 46 of 76 messages; plain "yes" and STOP go to rules by design |
| 40 new messages, rules only, **first run** | **34 / 40** | The honest score for wording the rules had not seen |
| 300 samples, rules only, first run | 297 / 300 | |
| 300 samples, rules only, now | 300 / 300 | Not proof: the rules were tuned on these chats |
| 40 new messages, rules only, now | 40 / 40 | Not proof: fixed after seeing the mistakes |
| 45 different samples, AI on | 45 / 45 | The free AI limit was reached: AI read only 19 of 85 messages |

## Mistakes we found and fixed
| Message | What went wrong | Cause |
|---|---|---|
| "Kal ghar pe koi nahi tha bhai, parso subah bhijwa do" | Booked tomorrow, not the day after (AI on) | The AI worked out the date itself. Now code decides when there is one clear day word |
| "New one: 45, Lake View Road" | "one:" was saved in the address | Text before a colon was kept |
| "UPI link bhej do, abhi pay karta hoon" | Asked for a time | "bhej do" (send) looked like a delivery request |
| "Please take me off your list, I don't want any more texts" | Returned the parcel, not opt-out (rules only) | "don't want" matched refusal |
| "रद्द मत कीजिए" (don't cancel) | Returned the parcel (rules only) | A bug that made the "don't cancel" rule never match |
| "before noon" | Booked afternoon (rules only) | "noon" matched first |

## Cost
Measured on the new messages with AI on: 116 messages x Rs 0.115 + Rs 1.00 AI = Rs 14.34 for 20 rescued, so **Rs 0.72 per rescued shipment**. One AI reading costs about Rs 0.022 (at $0.30 and $2.50 per million tokens, Rs 95 per dollar; these are our assumptions).

This is the cost when customers reply. The console also counts messages to people who never answer. Example: take 1,000 parcels where 35% reply and 65% of those are rescued. That is 1,000 openings + 650 reminders + 700 replies = 2,350 messages, about Rs 270, plus about Rs 10 of AI, for about 230 rescues: **about Rs 1.20 each**. The 35% and 65% are guesses until the pilot runs. This does not include staff time or hosting.

## Limits of this eval
- 40 new messages is a small test. We wrote them ourselves, so real customers will be harder.
- The free Gemini plan allows 15 calls a minute per model. Above that, keyword rules answer, and they are weaker on new wording.
