# Walkthrough, in simple English

## The idea in one line
**The AI understands, the code decides.** The AI only says "this person wants tomorrow evening". Plain code checks the rules, asks for a yes, and writes to the TMS.

## What each file does
| File | Job |
|---|---|
| `app/main.py` | Web addresses: eval hooks, webhook, chat, console, login |
| `app/agent.py` | The conversation: what to ask, when to confirm, when to give it to a person |
| `app/understand.py` | Message to facts (language, intents, day, slot). AI first, keyword rules as backup. Hides personal data |
| `app/address.py` | Reads house, landmark, pincode with code. The AI never sees them |
| `app/replies.py` | Every sentence the bot can say, in 4 languages |
| `app/writes.py` | The only file that changes the TMS. Save first, then send |
| `app/tms.py` | TMS client: rate limit, retries, paging |
| `app/worker.py` | Background: polling, reminder, finishing stuck writes |
| `app/db.py` | Tables |
| `app/config.py`, `brands.json` | Settings, and rules per brand |

## How one message travels
Customer writes: *"Kal ghar pe nahi tha, parso shaam ko aana"*.
1. `main.py` gets the text and calls `agent.handle()`.
2. `handle()` takes the lock for this chat, so two messages cannot run at the same time. It saves the message.
3. `address.parse()` looks for an address. There is none here.
4. `understand()` hides personal data and asks the AI. Answer: `reschedule, day_after_tomorrow, evening`. "Kal" is ignored because it is about yesterday.
5. `apply()` puts this in the **draft**. `check_date()` turns it into a real date and checks Sunday and the 3-day limit.
6. `next_step()` sees nothing is missing, so it asks: "Tuesday, 29 Dec, shaam. Sahi hai?"
7. Customer: "haan". Now `commit()` runs.
8. `writes.save()` stores the write with its key. `writes.send()` sends it.
9. Only when the TMS has it, the customer sees "Ho gaya".
Each step adds a line with a "Why?" to the timeline.

## How double booking is prevented
1. **Save first.** The write and its Idempotency-Key go into our database before we call the TMS.
2. **Same key on every retry.** The TMS sees it is the same request.
3. **Look first.** Before booking we read the parcel. If it already has a visit, we do not send.
4. **Read back.** If an answer was lost, we read the parcel and compare.
5. **Database rule.** The index `one_booking_per_parcel` allows one live booking per parcel.
6. **One lock per chat.** Five "yes" at the same moment give one booking.
Test: `tests/test_writes.py::test_saved_once_when_replies_are_lost`.

## 15 likely questions
1. **Why does the AI not call the TMS?** It can be wrong. Code is predictable and I can test it.
2. **Why fixed sentences?** The bot can then never promise a discount or refund.
3. **What if the AI is down?** We try a second model, then keyword rules. The chat keeps working.
4. **What if the TMS saves but the reply is lost?** We retry with the same key and read the parcel back.
5. **What if the TMS is fully down?** We say "NOT saved yet". The worker tries again and then tells the customer.
6. **Why polling and a webhook?** The webhook is fast but drops events. Polling finds what it missed.
7. **How do you respect 30 calls a minute?** We count calls per key. The poller may use only 18, so live chats keep room.
8. **What is hidden from the AI?** Names, phones, emails, numbers and places. Addresses are read by code only.
9. **How does STOP work?** The phone goes on a block list first, then we tell the TMS. The one send function checks the list, so ops cannot message either.
10. **Why is "stop wasting my time" not STOP?** It is anger, not a request to stop messages. We end politely.
11. **"Kal" on a Saturday?** That is Sunday. We say there is no Sunday delivery and offer Monday.
12. **How do you find the language?** By the script first (Hindi, Tamil), then by common Hinglish words, then the AI.
13. **Why one server process?** The chat locks are in memory. For more servers I would use Postgres locks.
14. **What does a rescue cost?** See `docs/eval_report.md`. Nearly all of it is messages, not AI.
15. **What is weak?** Free AI limits, one shared console password, no real WhatsApp, and no real delivery results yet.

## Role-play: a wrong reschedule
**Ritu:** Your bot booked Tuesday. The customer says they wanted Wednesday. The courier went for nothing.
**Me:** I am sorry. That cost you a trip. Let me open the timeline of this parcel.
**Me:** Here is what the customer wrote, what the bot understood, and the message "Tuesday, 29 Dec, evening. Is this correct?" The customer said yes, and we booked it once.
**Ritu:** So it is the customer's fault?
**Me:** No. The bot understood the day wrongly, and our question did not make it clear enough. Today your team calls the customer and fixes the visit. I add this exact message to our tests, fix the rule, and check the other bookings from this week for the same mistake.
**Ritu:** How do I know it will not happen again?
**Me:** I cannot promise zero mistakes. I can show you a weekly number: wrong bookings out of all bookings. If it goes above the limit we agree, unclear dates go to your team.

## What I left out, and why
- Real WhatsApp and voice: approval takes time. The chat proves the flow.
- Changing a booked visit: too risky for couriers, so a person does it.
- Many user accounts, queues, many servers: not needed for a pilot.
- I spent the time on safe writes, because one double booking hurts trust more than a missing feature.

## What I would measure in week 1
1. Reply rate, by language and by hour.
2. Wrong bookings: read 50 chats by hand every day.
3. Booked visits that were really delivered.
4. How often a person had to take over, and why.
5. Time from failed delivery to first message.
6. STOP rate. If it goes up, our messages are annoying.
