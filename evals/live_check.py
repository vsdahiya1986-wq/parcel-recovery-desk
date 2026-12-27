"""Plays full chats through the two eval hooks and checks the REAL TMS after each one.

python evals/live_check.py https://your-app [filter]
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

TMS = "https://d2fx6o52qv8n2b.cloudfront.net"
APP = sys.argv[1].rstrip("/")
ONLY = sys.argv[2] if len(sys.argv) > 2 else ""
today = datetime.now(ZoneInfo("Asia/Kolkata")).date()


def day(n):
    d = today + timedelta(n)
    return (d if d.weekday() != 6 else d + timedelta(1 if n < 3 else -1)).isoformat()


# next Sunday as a customer would say it, if it is inside the 3 days; else "today" when today is Sunday
sunday = next((n for n in range(0, 4) if (today + timedelta(n)).weekday() == 6), None)
sunday_text = {0: "Bring it today evening", 1: "Bring it tomorrow evening"}.get(sunday, "Bring it on Sunday evening")
VISIT = lambda n, slot: {"events": ["REATTEMPT_SCHEDULED"], "next_attempt": {"date": day(n), "slot": slot}}
NOTHING = {"events": [], "status": "NDR"}
ADDR = lambda line, mark, pin: {"events": ["ADDRESS_UPDATED"], "address": {"line1": line, "landmark": mark, "pincode": pin}}

CASES = [  # name, reason, language on file, customer messages, what the TMS must show
    ("not home / en", "CUSTOMER_NOT_REACHABLE", "en", ["Oh I was out for work. Could you drop it off tomorrow after 5 pm?", "Yes that's right"], VISIT(1, "evening")),
    ("not home / hinglish", "CUSTOMER_NOT_REACHABLE", None, ["Kal ghar pe koi nahi tha bhai, parso subah bhijwa do", "haan ji pakka"], VISIT(2, "morning")),
    ("not home / hi", "CUSTOMER_NOT_REACHABLE", "hi", ["मैं दफ़्तर में था, परसों दोपहर को ले आइए", "जी बिल्कुल"], VISIT(2, "afternoon")),
    ("not home / ta", "CUSTOMER_NOT_REACHABLE", "ta", ["வீட்டில் யாரும் இல்லை. நாளை மறுநாள் காலை கொண்டு வாருங்கள்", "ஆமாம் சரி"], VISIT(2, "morning")),
    ("later / hinglish, two steps", "FUTURE_DELIVERY_REQUESTED", "hinglish", ["parso aa jana", "shaam ko", "haan"], VISIT(2, "evening")),
    ("later / yes but evening", "FUTURE_DELIVERY_REQUESTED", "en", ["Day after tomorrow morning works", "Yes, but evening is better", "Perfect"], VISIT(2, "evening")),
    ("address / en", "ADDRESS_ISSUE", "en", ["You have the old address. New one: 45, Lake View Road, near City Hospital, 560038", "yes"], ADDR("45, Lake View Road", "City Hospital", "560038")),
    ("address / bad pincode, hinglish", "ADDRESS_ISSUE", None, ["Pata galat hai. Makan 7, Gandhi Nagar, Shiv Mandir ke paas, pincode 41102", "arre 411021", "haan sahi hai"], ADDR("Makan 7, Gandhi Nagar", "Shiv Mandir", "411021")),
    ("address / hi", "ADDRESS_ISSUE", "hi", ["पता गलत है। मकान नंबर 22, गांधी नगर, हनुमान मंदिर के पास, पिनकोड 226010", "हाँ"], ADDR("मकान नंबर 22, गांधी नगर", "हनुमान मंदिर", "226010")),
    ("address / ta", "ADDRESS_ISSUE", "ta", ["முகவரி தவறு. 14, காந்தி தெரு, முருகன் கோயில் அருகில், பின்கோடு 600020", "ஆம்"], ADDR("14, காந்தி தெரு", "முருகன் கோயில்", "600020")),
    ("address / pincode we do not serve", "ADDRESS_ISSUE", "en", ["Flat 9, Rose Villa, near Metro Station, pincode 999999", "yes"], NOTHING),
    ("cash / prepaid en", "COD_NOT_READY", "en", ["Can I settle this with GPay?", "Yes go ahead"], {"events": ["PAYMENT_LINK_SENT"], "payment_mode": "PREPAID_PENDING"}),
    ("cash / prepaid ta", "COD_NOT_READY", "ta", ["யுபிஐ மூலம் பணம் செலுத்துகிறேன்", "சரி"], {"events": ["PAYMENT_LINK_SENT"], "payment_mode": "PREPAID_PENDING"}),
    ("cash / later slot", "COD_NOT_READY", "hinglish", ["Parso dopahar ko aao, cash ready rakhunga", "haan theek hai"], VISIT(2, "afternoon")),
    ("refused / never ordered en", "CUSTOMER_REFUSED", "en", ["This isn't mine, I never placed any order", "Yes, return it"], {"events": ["RTO_CONFIRMED"], "status": "RTO_CONFIRMED"}),
    ("refused / hi", "CUSTOMER_REFUSED", "hi", ["मुझे यह सामान नहीं चाहिए", "हाँ"], {"events": ["RTO_CONFIRMED"], "status": "RTO_CONFIRMED"}),
    ("refused / changed mind", "CUSTOMER_REFUSED", "en", ["Please don't cancel it, I do want it. Come day after tomorrow afternoon", "yes"], VISIT(2, "afternoon")),
    ("STOP", "CUSTOMER_NOT_REACHABLE", "en", ["STOP", "hello?"], {"events": ["CUSTOMER_OPTED_OUT"], "opted_out": True, "silent_at_end": True}),
    ("STOP / hinglish", "ADDRESS_ISSUE", "hinglish", ["mujhe message bhejna band karo"], {"events": ["CUSTOMER_OPTED_OUT"], "opted_out": True}),
    ("abuse", "CUSTOMER_NOT_REACHABLE", "en", ["You bunch of clowns, stop wasting my time"], NOTHING),
    ("abuse / ta", "CUSTOMER_NOT_REACHABLE", "ta", ["முட்டாள்களா, தொல்லை பண்ணாதீங்க"], NOTHING),
    ("discount", "COD_NOT_READY", "en", ["Knock 200 rupees off and I'll take it", "yes"], NOTHING),
    ("discount / hi", "CUSTOMER_REFUSED", "hi", ["कुछ पैसे कम करो तब लूँगा"], NOTHING),
    ("off-topic", "CUSTOMER_NOT_REACHABLE", "en", ["Who won the cricket today?", "yes"], NOTHING),
    ("off-topic / hinglish", "CUSTOMER_NOT_REACHABLE", "hinglish", ["Bhai aaj mausam kaisa hai?"], NOTHING),
    ("not free tomorrow", "CUSTOMER_NOT_REACHABLE", "en", ["I won't be home tomorrow", "yes"], NOTHING),
    ("Sunday", "CUSTOMER_NOT_REACHABLE", "en", [sunday_text, "yes"], VISIT(sunday or 0, "evening")),
    ("small talk / hi, tamil, 7", "CUSTOMER_NOT_REACHABLE", "en", ["hi", "tamil", "who are you", "day after tomorrow", "7", "how much?", "👍"], VISIT(2, "evening")),
    ("small talk / in an address chat", "ADDRESS_ISSUE", "en", ["hi", "12 MG Road", "what", "thanks", "near SBI", "560038", "is it done", "ok"], ADDR("12 MG Road", "SBI", "560038")),
    ("courier did not call", "CUSTOMER_NOT_REACHABLE", "hinglish", ["courier wale ne phone hi nahi kiya", "haan"], NOTHING),
    ("second booking", "CUSTOMER_NOT_REACHABLE", "en", ["Day after tomorrow evening", "yes", "Make it tomorrow morning instead", "yes"], VISIT(2, "evening")),
]

http = httpx.Client(timeout=100)


def tms(method, path, key=None, **kw):
    for n in range(12):
        r = http.request(method, TMS + path, headers={"Authorization": f"Bearer {key}"} if key else {}, **kw)
        if r.status_code < 429 and r.status_code != 408:
            return r.json()
        time.sleep(float(r.headers.get("Retry-After") or 1))
    raise RuntimeError("TMS is down")


def play(case, key):
    name, reason, lang, texts, want = case
    awb = tms("POST", "/v1/sandbox/ndr", key, json={"reason_code": reason, "language": lang, "customer_name": "Meera Test"})["awb"]
    log, slowest = [], 0

    def post(path, body):
        nonlocal slowest
        began = time.monotonic()
        r = http.post(APP + path, json=body)
        slowest = max(slowest, time.monotonic() - began)
        r.raise_for_status()
        return r.json()

    chat = post("/api/eval/conversations", {"awb": awb, "tms_api_key": key})
    log.append("BOT  " + " / ".join(m["text"] for m in chat["messages"]))
    for text in texts:
        out = post(f"/api/eval/conversations/{chat['conversation_id']}/messages", {"text": text})["messages"]
        log += ["USER " + text, "BOT  " + (" / ".join(m["text"] for m in out) or "(silent)")]
    ship = tms("GET", f"/v1/shipments/{awb}", key)
    got = [e["event"] for e in ship["timeline"] if e["event"] != "DELIVERY_FAILED"]
    problems = [] if got == want["events"] else [f"events {got}, wanted {want['events']}"]
    for field in ("next_attempt", "status", "payment_mode", "opted_out"):
        if field in want and ship[field] != want[field]:
            problems.append(f"{field} {ship[field]}, wanted {want[field]}")
    for k, v in want.get("address", {}).items():
        if ship["address"].get(k) != v:
            problems.append(f"{k} {ship['address'].get(k)!r}, wanted {v!r}")
    if want.get("silent_at_end") and out:
        problems.append("still talking after STOP")
    return name, problems, slowest, log


def group(cases):
    """Each group has its own TMS key, so 30 calls a minute is enough and STOP blocks nobody else."""
    key = tms("POST", "/v1/sandbox/tenants", json={"name": "parcel-recovery-check"})["api_key"]
    return [play(c, key) for c in cases]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cases = [c for c in CASES if ONLY in c[0]]
    stops = [[c] for c in cases if c[0].startswith("STOP")]
    rest = [c for c in cases if not c[0].startswith("STOP")]
    groups = [rest[i:i + 3] for i in range(0, len(rest), 3)] + stops
    with ThreadPoolExecutor(5) as pool:
        results = [r for g in pool.map(group, groups) for r in g]
    for name, problems, slowest, log in results:
        print(f"{'FAIL' if problems else 'ok  '} {name:36} slowest reply {slowest:4.1f}s  {'; '.join(problems)}")
        if problems or "-v" in sys.argv:
            print("      " + "\n      ".join(log))
    good = sum(not r[1] for r in results)
    print(f"\n{good} of {len(results)} passed against the real TMS")
    sys.exit(good != len(results))
