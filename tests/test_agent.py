"""Whole conversations against the fake TMS, with keyword rules only (the AI is off)."""
import pytest

from app import agent, config, db, worker


def ship(fake, c):
    return fake.shipments[c.awb]


@pytest.mark.parametrize("first,yes,lang", [
    ("Please come tomorrow evening", "Yes, correct", "en"),
    ("Main ghar pe nahi tha, kal shaam ko bhej do", "Haan sahi hai", "hinglish"),
    ("हाँ चाहिए, कल शाम में आ जाइए।", "हाँ, सही है", "hi"),
    ("ஆம் வேண்டும். நாளை மாலை வாருங்கள்.", "ஆம், சரி", "ta")])
def test_reschedule_in_four_languages(fake, chat, first, yes, lang):
    c = chat(language=None)
    c(first)
    assert fake.writes(c.awb) == []  # nothing before the yes
    c(yes)
    assert ship(fake, c)["next_attempt"] == {"date": "2026-12-29", "slot": "evening"}
    assert fake.writes(c.awb) == ["reattempt"]
    assert c.row["lang"] == lang and c.row["status"] == "resolved" and c.row["outcome"] == "reattempt"


def test_day_and_slot_in_separate_messages(fake, chat):
    c = chat()
    assert "What time" in c("tomorrow")
    c("morning"), c("ok")
    assert ship(fake, c)["next_attempt"]["slot"] == "morning"


def test_yes_but_evening_changes_and_asks_again(fake, chat):
    c = chat()
    c("tomorrow morning please")
    assert "evening" in c("Yes, but evening")
    assert fake.writes(c.awb) == []
    c("yes")
    assert ship(fake, c)["next_attempt"]["slot"] == "evening"


def test_kal_on_saturday_offers_monday(fake, chat, clock):
    clock.set(2026, 12, 26, 10)
    c = chat(language="hinglish")
    reply = c("kal shaam ko aa jao")
    assert "Sunday ko delivery nahi hoti" in reply and "Monday, 28 Dec" in reply
    c("haan")
    assert ship(fake, c)["next_attempt"]["date"] == "2026-12-28"


def test_sunday_on_thursday_stays_inside_three_days(fake, chat, clock):
    clock.set(2026, 12, 24, 10)
    c = chat()
    assert "Saturday, 26 Dec" in c("come on sunday evening")


@pytest.mark.parametrize("text", ["What is the cricket score today?", "kal ghar pe nahi tha", "I won't be home tomorrow",
                                  "Give me a discount and I will take it"])
def test_not_a_booking(fake, chat, text):
    c = chat()
    c(text), c("yes")
    assert fake.writes(c.awb) == []


def test_dont_cancel_is_not_a_refusal(fake, chat):
    c = chat("CUSTOMER_REFUSED")
    assert "send the parcel back" not in c("Please don't cancel my order")
    c("yes")
    assert fake.writes(c.awb) == []


def test_address_with_bad_then_good_pincode(fake, chat):
    c = chat("ADDRESS_ISSUE")
    assert "6 digits" in c("The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 40002")
    c("Sorry, it is 400021"), c("yes")
    a = ship(fake, c)["address"]
    assert (a["line1"], a["landmark"], a["pincode"], a["city"]) == ("Flat 302, Shanti Apartments", "SBI ATM", "400021", "Mumbai")
    assert fake.writes(c.awb) == ["address"]  # no visit was booked


def test_address_piece_by_piece_and_unserved_pincode(fake, chat):
    c = chat("ADDRESS_ISSUE")
    c("my address is wrong"), c("12, MG Road")
    assert "pincode" in c("Hanuman temple")
    assert "do not deliver" in c("999999")
    c("560038"), c("yes")
    assert ship(fake, c)["address"] == {"line1": "12, MG Road", "landmark": "Hanuman temple", "city": "Bengaluru", "pincode": "560038"}


def test_address_and_time_together(fake, chat):
    c = chat("ADDRESS_ISSUE")
    c("House 14, Kamaraj Nagar, near Government school, pincode 600020. Come tomorrow evening"), c("yes")
    assert fake.writes(c.awb) == ["address", "reattempt"]


def test_prepaid(fake, chat):
    c = chat("COD_NOT_READY")
    c("Can I pay online instead?"), c("yes")
    assert fake.writes(c.awb) == ["payment-mode"]


def test_cash_later_replaces_online_offer(fake, chat):
    c = chat("COD_NOT_READY")
    c("I will pay online"), c("Actually come tomorrow evening, cash will be ready"), c("yes")
    assert fake.writes(c.awb) == ["reattempt"]


def test_refusal_needs_a_yes(fake, chat):
    c = chat("CUSTOMER_REFUSED")
    c("I never ordered this. Cancel it.")
    assert fake.writes(c.awb) == []
    c("yes")
    assert ship(fake, c)["status"] == "RTO_CONFIRMED"


def test_no_after_confirm_writes_nothing(fake, chat):
    c = chat()
    c("tomorrow evening")
    assert "nothing is saved" in c("no")
    assert fake.writes(c.awb) == []


def test_abuse_closes_but_rude_request_is_handled(fake, chat):
    c = chat()
    assert "HELP" in c("You people are useless idiots, stop wasting my time")
    assert c.row["status"] == "closed" and not ship(fake, c)["opted_out"]
    d = chat()
    assert "Is this correct" in d("You idiots, come tomorrow evening")


@pytest.mark.parametrize("text", ["STOP", "stop!!", "stop bhejna band karo", "don't message me again", "मैसेज मत भेजो", "மெசேஜ் அனுப்பாதீர்கள்"])
def test_stop(fake, chat, text):
    c = chat()
    assert c(text) and ship(fake, c)["opted_out"]
    assert c("hello?") == ""  # silent from now on
    assert agent.send_message(c.row, "hi", sender="ops") is False


def test_stop_covers_the_phone_but_only_for_that_key(fake, chat):
    chat(phone="9999999999")("STOP")
    assert chat(phone="9999999999").row["first_message_at"] is None
    assert chat(phone="9999999999", key="other-key").row["first_message_at"] is not None


def test_second_different_booking_goes_to_a_person(fake, chat):
    c = chat()
    c("tomorrow evening"), c("yes")
    assert "already booked" in c("tomorrow evening")
    assert "person" in c("make it day after tomorrow morning")
    c("yes")
    assert fake.writes(c.awb) == ["reattempt"] and c.row["status"] == "needs_human"


def test_one_reminder_then_ops(fake, chat):
    c = chat()
    late = "UPDATE conversations SET last_message_at = now() - interval '1 day' WHERE id=%s"
    for _ in range(3):
        db.run(late, c.id)
        worker.remind()
    assert db.one("SELECT count(*) AS n FROM messages WHERE conversation_id=%s", c.id)["n"] == 2
    assert c.row["status"] == "needs_human" and c.row["outcome"] == "no_reply"


def test_brand_rules(fake, chat, monkeypatch):
    monkeypatch.setitem(config.BRANDS, "NoReturns", {"actions": ["reattempt"], "tone": "friendly"})
    c = chat("CUSTOMER_REFUSED", brand="NoReturns")
    assert "👋" in c.opening()
    c("cancel it"), c("yes")
    assert fake.writes(c.awb) == [] and c.row["status"] == "needs_human"


@pytest.mark.parametrize("text", ["This isn't mine, I never placed any order", "Nobody ordered this, wrong person",
                                  "Ye mera nahi hai, maine order nahi kiya", "यह किसी और का पार्सल है, मैंने ऑर्डर नहीं किया",
                                  "இது என்னுடையது இல்லை"])
def test_never_ordered_in_other_words(fake, chat, text):
    c = chat("CUSTOMER_REFUSED")
    c(text)
    assert fake.writes(c.awb) == []
    c("yes")
    assert fake.writes(c.awb) == ["rto"]


# ---------- what real people type first ----------

ASK = "Which day and time"


@pytest.mark.parametrize("text", ["hi", "Hello", "hii", "good morning", "namaste", "वणக்கம்".replace("वण", "வண"), "नमस्ते", "hello sir"])
def test_hello_gets_a_hello(chat, text):
    reply = chat()(text)
    assert any(w in reply for w in ("Hello Asha", "Namaste Asha", "நான்", "नमस्ते Asha")) and "did not understand" not in reply


@pytest.mark.parametrize("text,lang", [("tamil", "ta"), ("தமிழ்", "ta"), ("Talk in Hindi please", "hi"), ("हिंदी", "hi"),
                                       ("hinglish", "hinglish"), ("tamil la pesunga", "ta"), ("can you speak english", "en")])
def test_customer_can_ask_for_a_language_and_it_stays(chat, text, lang):
    c = chat(language="hi" if lang == "en" else "en")
    c(text)
    assert c.row["lang"] == lang
    c("please come tomorrow evening")
    assert c.row["lang"] == lang


def test_language_words_that_are_not_a_wish(chat):
    for text in ("I live in Tamil Nadu", "I don't know hindi"):
        c = chat()
        c(text)
        assert c.row["lang"] == "en"
    assert "English, Hindi, Hinglish or Tamil" in chat()("telugu")


def test_each_reason_repeats_its_own_question(chat):
    for reason, words in (("CUSTOMER_NOT_REACHABLE", ASK), ("ADDRESS_ISSUE", "pincode"), ("COD_NOT_READY", "pay online"),
                          ("CUSTOMER_REFUSED", "send it back")):
        assert words in chat(reason)("hi") and words in chat(reason)("ok")


@pytest.mark.parametrize("text,answer", [("how much do I have to pay", "₹499"), ("who are you", "automated delivery assistant"),
                                         ("which parcel", "Kurta"), ("are you a human?", "automated"),
                                         ("can i open before paying", "HELP"), ("blah blah", "HELP"), ("thanks", "welcome")])
def test_plain_questions_get_an_answer(chat, text, answer):
    reply = chat()(text)
    assert answer in reply and ASK in reply


@pytest.mark.parametrize("text,date,slot", [
    ("I am free tomorrow evening", 29, "evening"), ("tomorrow after 6", 29, "evening"), ("tomorrow 10-12", 29, "morning"),
    ("tomorrow before 12", 29, "morning"), ("tomorrow between 1 and 3", 29, "afternoon"), ("tomorow evning", 29, "evening"),
    ("2moro mrng", 29, "morning"), ("I am free tomorrow after 6", 29, "evening"), ("I am home tomorrow at 5", 29, "evening"),
    ("tomorrow 10 to 12 pm", 29, "morning"), ("tomorrow 9 am", 29, "morning"), ("tomorrow 4 to 6 pm", 29, "evening"),
    ("I am busy today, tomorrow 2 o'clock", 29, "afternoon"), ("kal 11 baje", 29, "morning"), ("நாளை 5 மணி", 29, "evening"),
    ("कल 4 बजे के बाद", 29, "evening"), ("tomorrow by 11", 29, "morning"), ("tomorrow around 1:30", 29, "afternoon"), ("I'm not free tomorrow, come wednesday evening", 30, "evening")])
def test_ways_to_say_a_time(fake, chat, text, date, slot):
    c = chat()
    assert "discount" not in c(text)
    c("👍")
    assert ship(fake, c)["next_attempt"] == {"date": f"2026-12-{date}", "slot": slot}


def test_a_bare_number_answers_the_question(fake, chat):
    c = chat()
    c("tomorrow"), c("7"), c("yes")
    assert ship(fake, c)["next_attempt"] == {"date": "2026-12-29", "slot": "evening"}
    c = chat()
    c("evening"), c("30"), c("yes")
    assert ship(fake, c)["next_attempt"] == {"date": "2026-12-30", "slot": "evening"}


def test_a_question_is_never_a_yes(fake, chat):
    c = chat()
    c("tomorrow evening")
    for text in ("ok how much?", "is it done", "yes?", "hi", "what", "tamil", "blah"):
        c(text)
        assert fake.writes(c.awb) == [], text
    c("ok")
    assert fake.writes(c.awb) == ["reattempt"]


def test_chat_words_are_never_saved_as_an_address(fake, chat):
    c = chat("ADDRESS_ISSUE")
    for text in ("hi", "12 MG Road", "what", "hello", "tamil", "english", "thanks", "tomorrow evening"):
        c(text)
    assert c.row["draft"]["address"] == {"line1": "12 MG Road"}
    c("no landmark"), c("560038")
    c("yes")
    assert ship(fake, c)["address"]["landmark"] == "none" and fake.writes(c.awb) == ["address", "reattempt"]


@pytest.mark.parametrize("text", ["wrong number", "I already received it", "item is damaged", "mera order mil gaya", "I want to file a complaint"])
def test_problems_go_to_a_person(fake, chat, text):
    c = chat()
    c(text)
    assert c.row["status"] == "needs_human" and fake.writes(c.awb) == []


def test_every_sentence_exists_in_every_language():
    from app.replies import LANGS, T, say
    v = dict(name="A", brand="B", item="C", amount=1, awb="D", date="d", slot="s", days="x", pin="1", missing="m", parts="p",
             line1="l", landmark="k", city="c", pincode="p")
    for key, texts in T.items():
        assert len(texts) == 4 and all(say(key, lang, **v).strip() for lang in LANGS), key


@pytest.mark.parametrize("text", ["courier wale ne phone hi nahi kiya", "कूरियर ने फोन नहीं किया", "don't send it tomorrow, come wednesday",
                                  "don't stop my delivery", "do not call me", "I am home now", "change the time", "is payment link safe",
                                  "why was my parcel not delivered", "don't come tomorrow"])
def test_never_read_as_cancel_pay_or_stop(chat, text):
    c = chat()
    c(text)
    assert c.row["status"] == "active" and not {"rto", "prepaid"} & set(c.row["draft"])


@pytest.mark.parametrize("text", ["stop the delivery", "don't deliver", "dont send", "please stop delivery", "stop order", "no need", "return"])
def test_no_delivery_asks_before_sending_it_back(fake, chat, text):
    c = chat()
    assert "back to the seller" in c(text) and fake.writes(c.awb) == [] and c.row["status"] == "active"


@pytest.mark.parametrize("text", ["don't send me messages", "never send me anything", "do not send any more messages", "stop calling", "dont message me"])
def test_no_messages_is_still_stop(chat, text):
    c = chat()
    c(text)
    assert c.row["status"] == "opted_out"


@pytest.mark.parametrize("text", ["I already paid online", "I paid already", "the courier asked for extra money", "wrong size", "मदद चाहिए"])
def test_more_problems_for_a_person(chat, text):
    c = chat()
    c(text)
    assert c.row["status"] == "needs_human"


def test_any_time_after_three_is_not_the_morning(chat):
    assert "afternoon" in chat()("any time after 3pm tomorrow")


def test_sunday_later_this_week(chat):
    assert "do not deliver on Sunday" in chat()("sunday evening")
