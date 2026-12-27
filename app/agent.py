"""The conversation. understand.py says what the customer means; this file decides what happens.

The draft holds what the customer asked for. next_step() asks for what is missing, then asks to
confirm. Only a clear yes to that question runs commit(), which writes to the TMS.
"""
import re
import threading
from collections import defaultdict
from datetime import date, timedelta

from . import address, config, db, writes
from .replies import nice_date, say
from .tms import Tms, TmsDown
from .understand import LANGUAGES, SLOTS, WEEKDAYS, asked_language, can_answer, is_question, keywords, understand
from .writes import event

SLOT_END_HOUR = {"morning": 12, "afternoon": 16, "evening": 20}
ACTION_OF = {"slot": "reattempt", "address": "address", "prepaid": "prepaid", "rto": "rto"}

# ponytail: locks live in memory, which is right for one server process. With more, use pg_advisory_lock.
_locks = defaultdict(threading.RLock)


def lock(conv_id):
    return _locks[str(conv_id)]


def get(conv_id):
    return db.one("SELECT * FROM conversations WHERE id=%s", conv_id)


def update(conv, **fields):
    conv.update(fields)
    db.run(f"UPDATE conversations SET {', '.join(k + '=%s' for k in fields)} WHERE id=%s", *fields.values(), conv["id"])


# ---------- sending messages ----------

def is_opted_out(conv):
    return bool(db.one("SELECT 1 AS x FROM optouts WHERE account_id=%s AND phone=%s", conv["account_id"], conv["phone"]))


def send_message(conv, text, sender="bot", even_if_opted_out=False):
    """Every message to a customer goes through here, so STOP is checked in one place."""
    if is_opted_out(conv) and not even_if_opted_out:
        event(conv["id"], "message_blocked", sender, "the customer said STOP")
        return False
    db.run("INSERT INTO messages (conversation_id, sender, text) VALUES (%s,%s,%s)", conv["id"], sender, text)
    db.run("UPDATE conversations SET last_message_at=now(), first_message_at=COALESCE(first_message_at, now()) "
           "WHERE id=%s", conv["id"])
    return True


# ---------- starting a chat ----------

def start(ndr, api_key, source):
    """One chat per NDR. Calling this twice for the same NDR returns the same chat."""
    account_id = db.account_for(api_key)
    customer = ndr.get("customer") or {}
    allowed = config.brand_config(ndr.get("brand"))["languages"]
    lang = customer.get("preferred_language")
    lang = lang if lang in allowed else allowed[0]
    conv = db.one(
        "INSERT INTO conversations (account_id, awb, ndr_id, brand, reason, ndr, phone, source, lang) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *",
        account_id, ndr["awb"], ndr["ndr_id"], ndr.get("brand"), ndr.get("reason_code"), ndr,
        customer.get("phone") or "", source, lang)
    if not conv:
        return db.one("SELECT * FROM conversations WHERE account_id=%s AND ndr_id=%s", account_id, ndr["ndr_id"])
    event(conv["id"], "ndr_received", f"{ndr.get('reason_code')}: {ndr.get('courier_remark', '')}", f"from {source}")
    if is_opted_out(conv):
        update(conv, status="opted_out")
        event(conv["id"], "not_contacted", "", "this phone number said STOP before")
        return conv
    greet(conv)
    return conv


def greet(conv):
    """The first message: one opening per failure reason."""
    v, lang = values(conv), conv["lang"]
    reason = conv["reason"] if conv["reason"] in ("ADDRESS_ISSUE", "COD_NOT_READY", "CUSTOMER_REFUSED",
                                                  "FUTURE_DELIVERY_REQUESTED") else "CUSTOMER_NOT_REACHABLE"
    tone = config.brand_config(conv["brand"])["tone"]
    text = "\n".join([say(f"hello_{tone}", lang, **v), say(reason, lang, **v), say("footer", lang)])
    send_message(conv, text)
    event(conv["id"], "contacted", lang, f"opening for {reason}, " + (
        "language on file" if conv["ndr"]["customer"].get("preferred_language") else "no language on file, so English first"))


def values(conv):
    ndr = conv["ndr"]
    return {"name": (ndr["customer"].get("name") or "").split(" ")[0], "brand": conv["brand"],
            "item": (ndr.get("items") or [{}])[0].get("name") or "parcel", "amount": ndr.get("cod_amount"),
            "awb": conv["awb"]}


# ---------- dates ----------

def open_days(today):
    return [d for d in (today + timedelta(n) for n in range(1, 4)) if d.weekday() != 6]


def resolve_day(day, today):
    """'tomorrow' or 'monday' or '2026-12-29' -> a real date, always from today's date in India."""
    ahead = {"today": 0, "tomorrow": 1, "day_after_tomorrow": 2, "in_3_days": 3}
    if day in ahead:
        return today + timedelta(ahead[day])
    if day in WEEKDAYS:
        return today + timedelta((WEEKDAYS.index(day) - today.weekday()) % 7)
    try:
        return date.fromisoformat(day)
    except ValueError:
        return None


def check_date(day, slot, now):
    """Return (date to use or None, note key or None)."""
    today = now.date()
    next_sunday = day and day.weekday() == 6 and today <= day <= today + timedelta(6)
    if day is None or day < today or day > today + timedelta(3) and not next_sunday:
        return None, "bad_date"
    near = min(open_days(today), key=lambda d: (abs((d - day).days), d < day))
    if day.weekday() == 6:
        return near, "sunday"
    if day == today and now.hour >= SLOT_END_HOUR.get(slot, 20):
        return near, "too_late"
    return day, None


# ---------- one customer message ----------

def handle(conv_id, text):
    """Handle one message completely, TMS writes included, and return the replies."""
    with lock(conv_id):
        conv = get(conv_id)
        db.run("INSERT INTO messages (conversation_id, sender, text) VALUES (%s,'customer',%s)", conv_id, text)
        db.run("UPDATE conversations SET last_message_at=now(), customer_replied=true WHERE id=%s", conv_id)
        if is_opted_out(conv):
            event(conv_id, "no_reply_sent", "", "the customer said STOP before, so we stay silent")
            return []
        turn = Turn(conv, text)
        replies = turn.run()
        for reply in replies:
            send_message(conv, reply, even_if_opted_out=turn.stopping)
        return replies


class Turn:
    def __init__(self, conv, text):
        self.conv, self.text = conv, text
        self.draft = dict(conv["draft"])
        self.stopping = False
        self.notes = []  # short sentences placed before the next question

    # small helpers
    def t(self, key, **more):
        return say(key, self.conv["lang"], **{**values(self.conv), **more})

    def day(self, d):
        return nice_date(d, self.conv["lang"])

    def why(self, kind, detail, why):
        event(self.conv["id"], kind, detail, why)

    def reply(self, *parts, confirming=False, **fields):
        """Save the state and return one message."""
        update(self.conv, draft=self.draft, confirming=confirming, **fields)
        return ["\n".join([*self.notes, *parts])]

    def written(self):
        """What was already sent for this parcel: {'reattempt': body, ...}"""
        found = db.rows("SELECT action, body FROM writes WHERE account_id=%s AND awb=%s AND status<>'failed' "
                        "AND action<>'opt-out' ORDER BY id", self.conv["account_id"], self.conv["awb"])
        return {w["action"]: w["body"] for w in found}

    # the decision
    def run(self):
        conv, asked = self.conv, self.draft.pop("asked", None)
        opening = conv["reason"] == "ADDRESS_ISSUE" and "address" not in self.draft and "address" not in self.written()
        parts, safe_text = self.read_address(asked or ("line1" if opening else None))
        self.fill_number(asked)
        # when we have just asked for a piece of the address, the text may BE that piece: never show it to the AI
        facts = understand(self.text if not self.number else self.number, self.number or safe_text, self.topic(asked), conv["ndr"]["customer"].get("name") or "",
                           use_ai=not asked and safe_text != "[ADDRESS]")
        intents = set(facts["intents"])
        if parts:
            intents.add("address")
        allowed = config.brand_config(conv["brand"])["languages"]
        lang = facts["language"] if facts["language"] in allowed else conv["lang"]
        wanted = asked_language(self.text)
        if conv["lang_chosen"] and wanted not in LANGUAGES and self.text.isascii():
            lang = conv["lang"]  # "tamil", then "tomorrow evening": keep answering in Tamil
        update(conv, lang=lang, lang_chosen=conv["lang_chosen"] or wanted in allowed, ai_inr=float(conv["ai_inr"]) + facts["cost"])
        self.why("understood", ", ".join(sorted(intents)) + "".join(
            f", {k}={facts[k]}" for k in ("day", "slot") if facts[k]), f"read by {facts['source']}, language {lang}")

        if "stop" in intents:
            return self.stop()
        if conv["human"]:
            self.why("no_reply_sent", "", "a person has taken over this chat")
            return []
        if conv["status"] == "saving":
            self.notes.append(self.t("still_saving"))
            return self.to_human("new message while the last write is not saved yet") if intents & {
                "reschedule", "address", "pay_online", "refuse", "human", "deny", "problem", "abuse"} and not is_question(self.text) else self.reply()
        if conv["status"] == "needs_human" and conv["outcome"] == "no_reply":
            update(conv, status="active", outcome=None)

        if "problem" in intents:
            return self.to_human("already delivered, damaged, wrong number or a complaint: only a person can solve it")
        wants = intents & {"reschedule", "address", "pay_online", "refuse", "human"}
        if facts["day"] or facts["slot"]:
            wants.add("reschedule")
        if "abuse" in intents and not wants:
            self.draft = {}
            self.why("closed", "", "rude message with no request in it, so we end politely")
            return self.reply(self.t("polite_close"), status="closed")
        if "human" in wants:
            return self.to_human("the customer asked for a person")
        if conv["status"] == "closed" and wants:
            update(conv, status="active")
        if "discount" in intents:
            self.why("no_promise", "", "asked for money off: we never promise that")
            self.notes.append(self.t("no_offers"))
            wants &= {"address", "pay_online"} | ({"reschedule"} if facts["day"] or facts["slot"] else set())

        self.answer(intents, wanted)
        before = {k: v for k, v in self.draft.items()}
        if handoff := self.apply(wants, facts, parts, "confirm" in intents):
            return handoff
        changed = self.draft != before
        if conv["confirming"] and not changed and not self.notes:
            if "confirm" in intents and "deny" not in intents and not is_question(self.text):
                return self.commit()
            if "deny" in intents:
                self.draft.pop("rto", None)
                self.draft.pop("prepaid", None)
                self.why("not_confirmed", "", "the customer said no, so nothing was written")
                return self.reply(self.t("what_change"))
        if not wants and not changed and not self.notes:
            if "off_topic" in intents:
                self.notes.append(self.t("only_delivery"))
                self.why("steered_back", "", "not about the delivery")
            elif intents == {"other"} and (self.draft or not self.written()):
                self.notes.append(self.t("not_clear"))
        if not self.draft and not self.notes and self.written() and not wants:
            return self.reply(self.t("thanks"))
        return self.next_step()

    def read_address(self, asked):
        """parse() may use our last question as a hint, but 'what', 'no' or 'tomorrow' is not a landmark."""
        parts, safe_text = address.parse(self.text)
        if parts or not asked:
            return parts, safe_text
        said = set(keywords(self.text)["intents"])
        if asked == "landmark" and (said == {"deny"} or re.search(r"\b(?:no|nahi|without|any|koi) (?:\w+ )?landmark", self.text, re.I)):
            return {"landmark": "none"}, "[ADDRESS]"
        return address.parse(self.text, asked) if said <= {"other", "off_topic"} else ({}, self.text)

    def fill_number(self, asked):
        """A bare number answers our last question: '7' is an hour, '29' is a date."""
        slot, n = self.draft.get("slot"), address.ascii_digits(self.text).strip(" .")
        self.number = ""
        if slot and not asked and not self.conv["confirming"] and n.isdigit() and 0 < int(n) < 32:
            if slot.get("date") and int(n) < 24:
                self.number = f"{n} o'clock"
            elif slot.get("slot") and not slot.get("date"):
                self.number = f"{n}th"

    def answer(self, intents, wanted):
        """Short answers to small talk and plain questions, placed before our next question."""
        booked = self.written().get("reattempt")
        if "language" in intents:
            self.notes.append(self.t("lang_ok" if self.conv["lang"] == wanted else "lang_no"))
        elif "greeting" in intents or "who" in intents:
            self.notes.append(self.t("hello_" + config.brand_config(self.conv["brand"])["tone"]))
        elif "thanks" in intents:
            self.notes.append(self.t("welcome"))
        elif "amount" in intents:
            self.notes.append(self.t("amount_is"))
        elif "special" in intents:
            self.notes.append(self.t("no_special"))
        elif "question" in intents and not intents & {"reschedule", "address", "pay_online", "refuse", "discount"}:
            if booked:
                self.notes.append(self.t("already_booked", date=self.day(date.fromisoformat(booked["date"])), slot=self.t(booked["slot"])))
            else:
                self.notes.append(self.t("about_parcel" if can_answer(self.text) else "dont_know"))

    def topic(self, asked):
        """Tells the AI what our last message was about."""
        if self.conv["confirming"]:
            return "confirm yes or no: " + " and ".join(k for k in self.draft if k in ACTION_OF)
        return asked or ("choose a time" if self.draft.get("slot") else self.conv["reason"])

    def apply(self, wants, facts, parts, said_yes):
        """Put what the customer wants into the draft. Returns a reply only when a person must decide."""
        done, draft = self.written(), self.draft
        blocked = {ACTION_OF[k] for k in ACTION_OF} - set(config.brand_config(self.conv["brand"])["actions"])
        need = {"reschedule": "reattempt", "address": "address", "pay_online": "prepaid", "refuse": "rto"}
        if any(need.get(w) in blocked for w in wants):
            return self.to_human("this brand does not allow the bot to do that")
        if "rto" in done and wants - {"refuse"}:
            return self.to_human("the parcel is already going back")
        if "refuse" in wants and not (facts["day"] or facts["slot"]):
            if "rto" in done:
                self.notes.append(self.t("already_done"))
                return self.reply()
            if "reattempt" in done:
                return self.to_human("wants to cancel after a visit was booked")
            draft.clear()
            draft["rto"] = True
            return None
        if wants:
            draft.pop("rto", None)
        if "pay_online" in wants:
            if "payment-mode" in done:
                self.notes.append(self.t("already_done"))
                return self.reply()
            draft["prepaid"] = True
        if "address" in wants:
            new = {**draft.get("address", {}), **parts}
            if "area" in new and "line1" in parts and "line1" not in draft.get("address", {}) and "area" not in parts:
                new["line1"] = f"{parts['line1']}, {new.pop('area')}"
            if parts.get("pincode"):
                new.pop("bad_pincode", None)
            draft["address"] = new
            if new.get("bad_pincode"):
                self.notes.append(self.t("bad_pincode", pin=new.pop("bad_pincode")))
                new.pop("pincode", None)
        # "send me the UPI link" or a new address alone is not a request for a visit
        if "reschedule" in wants and (facts["day"] or facts["slot"] or not wants & {"address", "pay_online"}):
            if self.conv["confirming"] and not said_yes and "pay_online" not in wants:
                draft.pop("prepaid", None)  # "I'll pay cash tomorrow" replaces the online offer
            return self.apply_time(facts, done.get("reattempt"))
        return None

    def apply_time(self, facts, booked):
        now = config.now_ist()
        slot = dict(self.draft.get("slot") or {})
        if facts["slot"]:
            slot["slot"] = facts["slot"]
        if facts["day"]:
            wanted = resolve_day(facts["day"], now.date())
            slot["date"] = wanted.isoformat() if wanted else None
        if booked:
            same = all(slot.get(k, booked[k]) in (booked[k], "any") for k in ("date", "slot"))
            if not same:
                return self.to_human("a different second booking for the same parcel is never sent to the TMS")
            self.draft.pop("slot", None)
            self.notes.append(self.t("already_booked", date=self.day(date.fromisoformat(booked["date"])),
                                     slot=self.t(booked["slot"])))
            return self.reply()
        if "date" in slot:
            day, note = check_date(resolve_day(slot["date"] or "", now.date()), slot.get("slot"), now)
            if note:
                self.notes.append(self.t(note, date=self.day(day) if day else ""))
                self.why("date_changed", slot["date"] or "", {
                    "sunday": "no deliveries on Sunday", "too_late": "that time is over today",
                    "bad_date": "only today to 3 days ahead"}[note])
            slot["date"] = day.isoformat() if day else None
            if not day:
                slot.pop("date")
            elif slot.get("slot") == "any":
                slot["slot"] = next((s for s in SLOTS if day > now.date() or now.hour < SLOT_END_HOUR[s]), "evening")
        self.draft["slot"] = slot
        return None

    def next_step(self):
        """Ask for the first missing thing, or ask to confirm."""
        draft = self.draft
        if "address" in draft:
            a = draft["address"]
            if a.get("pincode") and not a.get("checked"):
                self.check_pincode(a)
            missing = [k for k in ("line1", "landmark", "pincode") if not a.get(k)]
            if missing:
                draft["asked"] = missing[0]
                self.why("asked", ", ".join(missing), "the courier needs house number, landmark and pincode")
                return self.reply(self.t("ask_address", missing=", ".join(self.t(m) for m in missing)))
            a["city"] = address.CITY_BY_PIN.get(a["pincode"][:3]) or self.conv["ndr"]["address"].get("city") or ""
        if "slot" in draft:
            day, slot = draft["slot"].get("date"), draft["slot"].get("slot")
            if day and not slot:
                return self.reply(self.t("ask_slot", date=self.day(date.fromisoformat(day))))
            if slot and not day:
                days = ", ".join(self.day(d) for d in open_days(config.now_ist().date()))
                return self.reply(self.t("ask_day", days=days))
            if not day:
                return self.reply(self.t("ask_time"))
        if draft:
            self.why("asked_to_confirm", ", ".join(k for k in draft if k in ACTION_OF), "nothing is written before a yes")
            return self.reply(self.t("confirm", parts=self.summary(draft)), confirming=True)
        if self.written():
            return self.reply()
        if self.conv["reason"] == "ADDRESS_ISSUE":  # ask the question of the opening again
            return self.reply(self.t("ask_address", missing=", ".join(self.t(m) for m in ("line1", "landmark", "pincode"))))
        return self.reply(self.t({"COD_NOT_READY": "ask_pay", "CUSTOMER_REFUSED": "ask_again"}.get(self.conv["reason"], "ask_time")))

    def check_pincode(self, a):
        try:
            ok = Tms(db.api_key_of(self.conv["account_id"])).pincode_ok(a["pincode"])
        except TmsDown:
            return self.why("pincode_not_checked", "", "the TMS is down; it will check again when we write")
        a["checked"] = True
        if not ok:
            self.notes.append(self.t("not_served", pin=a.pop("pincode")))
            a.pop("checked")
        self.why("pincode_checked", "served" if ok else "not served", "checked with the TMS before asking to confirm")

    def summary(self, draft):
        lines = []
        if "rto" in draft:
            lines.append(self.t("part_rto"))
        if "address" in draft:
            lines.append(self.t("part_address", **{k: draft["address"][k] for k in ("line1", "landmark", "city", "pincode")}))
        if "prepaid" in draft:
            lines.append(self.t("part_prepaid"))
        if "slot" in draft:
            lines.append(self.t("part_slot", date=self.day(date.fromisoformat(draft["slot"]["date"])),
                                slot=self.t(draft["slot"]["slot"])))
        return "\n".join(lines)

    # writing
    def commit(self):
        """The customer said yes: save every write, then send them in order."""
        draft, conv = self.draft, self.conv
        self.why("confirmed", ", ".join(draft), "the customer said yes")
        if "slot" in draft:  # the day may have passed while we waited for the yes
            now = config.now_ist()
            day, note = check_date(date.fromisoformat(draft["slot"]["date"]), draft["slot"]["slot"], now)
            if note:
                self.notes.append(self.t(note, date=self.day(day) if day else ""))
                draft["slot"] = {"slot": draft["slot"]["slot"], **({"date": day.isoformat()} if day else {})}
                return self.next_step()
        todo = []
        if "rto" in draft:
            todo.append(("rto", "rto", {"reason": "Customer does not want the parcel"}))
        if "address" in draft:
            todo.append(("address", "address", {k: draft["address"][k] for k in ("line1", "landmark", "city", "pincode")}))
        if "prepaid" in draft:
            todo.append(("prepaid", "payment-mode", {"mode": "prepaid"}))
        if "slot" in draft:
            todo.append(("slot", "reattempt", {**draft["slot"], "note": "Customer confirmed on chat"}))

        saved, waiting = {}, False
        for part, action, body in todo:
            try:
                write = writes.save(conv, action, body)
            except writes.SecondBooking:
                return self.to_human("a different second booking for the same parcel is never sent to the TMS")
            if waiting:
                continue  # keep the order: it goes after the write that is stuck
            status, error = writes.send(write)
            if status == "failed":
                return self.write_failed(part, error)
            waiting = status == "pending"
            if not waiting:
                saved[part] = draft[part]
        if waiting:
            self.draft = {}
            return self.reply(self.t("not_saved"), status="saving")
        self.draft = {}
        more = [self.t("link_sent")] if "prepaid" in saved else []
        if "slot" not in saved and "rto" not in saved and "reattempt" not in self.written():
            more.append(self.t("want_time"))
        text = self.t("done", parts=self.summary(saved))
        out = self.reply(text, *more)
        mark_resolved(conv)
        return out

    def write_failed(self, part, error):
        if part == "address" and error == "NOT_SERVICEABLE":
            self.notes.append(self.t("not_served", pin=self.draft["address"].pop("pincode")))
            return self.next_step()
        if part == "slot" and error in ("SUNDAY", "BAD_DATE"):
            self.notes.append(self.t("bad_date"))
            self.draft["slot"].pop("date")
            return self.next_step()
        return self.to_human(f"the TMS did not accept it: {error}")

    # endings
    def to_human(self, reason):
        self.draft = {}
        self.why("handed_to_ops", "", reason)
        return self.reply(self.t("to_human"), status="needs_human")

    def stop(self):
        """Block first, then tell the TMS. The block works even when the TMS is down."""
        conv, self.stopping, self.draft = self.conv, True, {}
        db.run("INSERT INTO optouts (account_id, phone) VALUES (%s,%s) ON CONFLICT DO NOTHING", conv["account_id"], conv["phone"])
        db.run("UPDATE conversations SET status='opted_out', draft='{}', confirming=false WHERE account_id=%s AND phone=%s",
               conv["account_id"], conv["phone"])
        self.why("opted_out", "", "the customer said STOP: one last message, then silence")
        writes.send(writes.save(conv, "opt-out", {}))
        self.notes = []
        return self.reply(self.t("opted_out"), status="opted_out")


def mark_resolved(conv):
    """Outcome = every kind of write that is really saved in the TMS for this chat."""
    done = db.rows("SELECT DISTINCT action FROM writes WHERE conversation_id=%s AND status='done' AND action<>'opt-out'", conv["id"])
    outcome = "+".join(sorted(d["action"] for d in done))
    status = "opted_out" if is_opted_out(conv) else "resolved"
    update(conv, status=status, outcome=outcome)
    db.run("UPDATE conversations SET resolved_at=COALESCE(resolved_at, now()) WHERE id=%s", conv["id"])
    event(conv["id"], "resolved", outcome, "every write is saved in the TMS")
