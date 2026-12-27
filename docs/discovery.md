# Discovery: NDR rescue pilot for Dellivery

Sources: client brief, kick-off call, 2,000 NDR events, 300 sample chats, and tests against the real TMS sandbox.

## Users
| Who | What they need |
|---|---|
| Customer | Fix the delivery in their own language, in a few messages, without a call |
| NDR desk (40 people, lead Fatima) | See every chat, take over the hard ones, stop calling people one by one |
| Ops head (Ritu) | Fewer returns, rescued count, cost per rescue, no broken promises |
| TMS team (Karan) | No double bookings, no more than 30 calls a minute per key |
| Brands and Legal | No discounts promised, no phone or address in AI logs, STOP respected |

## Today
A delivery fails, the event goes to a spreadsheet, and a person calls. They reach about 35%, usually after the parcel is already marked for return. About 18% of COD orders fail at first; each return costs the brand Rs 150 to 200.

**What the data says (2,000 events):** not reachable 38%, address problem 23%, asked for later 14%, refused 13%, cash not ready 12%. So up to about 87% are not refusals and could be fixed. About 31% have no language on file, so we detect it from the message.

**What the TMS really does (tested):**
- Without the same Idempotency-Key it accepts a second booking, and even a booking after a return. Our code must stop both.
- It answers 500 at random and 429 after 30 calls a minute.
- Opt-out covers one parcel, not the phone number. We keep our own list by phone.
- New NDRs appear on the last page, so we read from the end.

## Success metrics
| Goal in 4 weeks | How we measure it |
|---|---|
| RTO 31% to below 24% | Final parcel status in the TMS, pilot brands against similar brands without the bot |
| Re-attempt success above 70% | Booked visits that end as delivered, from the TMS |
| Median resolve time under 2 hours | First message to saved write (console) |
| First message within 30 minutes | Webhook at once, full poll every 5 minutes as backup |
| Cost under Rs 10 per rescue | AI cost + Rs 0.115 per message, divided by rescued parcels (console) |

The first two need real deliveries, so this build cannot prove them. The console shows the other three.

"Rescued" means the TMS has a saved new visit, address or online payment. It does not mean delivered yet.

## Scope
**In:** 5 failure reasons; English, Hinglish, Hindi, Tamil; new slot, address, online payment, return, STOP; one reminder; ops console with takeover; rules per brand.

**Out, and why:**
- Real WhatsApp: needs business approval and templates. The web chat has the same message flow.
- Voice calls: chat covers the main need first.
- Discounts and refunds: brands do not allow them.
- Changing a visit that is already booked: couriers get penalised, so a person decides.
- Separate user accounts for the desk: one shared password is enough for a pilot, not for full launch.

## Risks
| Risk | What we do |
|---|---|
| Double booking | Save first, same key on every retry, read back, database rule: one booking per parcel |
| TMS down | Tell the customer it is not saved yet, retry later, never say "done" falsely |
| AI wrong or down | AI only labels the message; code checks rules; customer must say yes; keyword rules as backup |
| Bot invents a promise | Customers get only pre-written sentences |
| Personal data leaks | Address is read by code; names, numbers and places are hidden before the AI |
| Customer said STOP | Checked in the one function that sends messages, also for ops staff |
| Few customers reply | Measure reply rate in week 1; test the first message and the time of sending |

## Questions for the client
1. Is a STOP for one brand a STOP for all brands on that phone number? We assume yes.
2. Which hours may we send messages? We have no night block yet.
3. Who may change a booked visit, and how fast must the desk answer?
