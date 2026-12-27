"""Plays the sample chats through the real agent with a fake TMS and compares what was written with the gold.

python evals/run_eval.py rules                 all 300 samples, AI off
python evals/run_eval.py ai 60                 60 different samples, AI on
python evals/run_eval.py ai 40 new_messages    the 40 new messages, AI on
Results go to evals/results_*.json
"""
import json
import os
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
mode = sys.argv[1] if len(sys.argv) > 1 else "rules"
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 10 ** 6
dataset = sys.argv[3] if len(sys.argv) > 3 else "sample_conversations"
if mode == "rules":
    os.environ["AI_API_KEY"] = ""

import httpx  # noqa: E402
import pgserver  # noqa: E402

from app import agent, config, db, tms, worker  # noqa: E402
from tests.fake_tms import FakeTms  # noqa: E402

MONDAY = datetime(2026, 12, 28, 9, tzinfo=config.IST)  # fixed, so that tomorrow and the day after are never Sunday
WROTE = {"reattempt": ["reattempt"], "address_update": ["address"], "prepaid": ["payment-mode"], "rto": ["rto"], "opt_out": ["opt-out"]}


def judge(gold, shipment, writes, replies, conv):
    """Return a list of problems. Empty means correct."""
    bad = []
    if writes != WROTE.get(gold["action"], []):
        bad.append(f"wrote {writes or 'nothing'}, wanted {gold['action']}")
    elif gold["action"] == "reattempt":
        want = {"date": (MONDAY.date() + timedelta(gold["day_offset"])).isoformat(), "slot": gold["slot"]}
        if shipment["next_attempt"] != want:
            bad.append(f"booked {shipment['next_attempt']}, wanted {want}")
    elif gold["action"] == "address_update":
        bad += [f"{k} is {shipment['address'].get(k)!r}, wanted {gold[k]!r}" for k in ("line1", "landmark", "pincode")
                if shipment["address"].get(k) != gold[k]]
        if gold.get("must_reject_pincode") and gold["must_reject_pincode"] not in replies[0]:
            bad.append("the bad pincode was not refused")
    elif gold["action"] == "close_politely" and "HELP" not in replies[0]:
        bad.append("did not close politely")
    elif gold["action"] == "no_reply" and conv["status"] != "needs_human":
        bad.append("not handed to ops")
    return bad


def main():
    rows = [json.loads(line) for line in open(HERE / f"{dataset}.jsonl", encoding="utf-8")]
    if limit < len(rows):  # different texts first, spread over the whole file
        different = list({json.dumps(r["customer_turns"], ensure_ascii=False): r for r in rows}.values())
        rows = different[::max(1, len(different) // limit)][:limit]
    fake, results, delays = FakeTms(), [], []
    tms.http = httpx.Client(base_url="http://tms.test", transport=fake.transport())
    config.now_ist = lambda: MONDAY
    for i, r in enumerate(rows):
        ndr = fake.add(f"E{i}", r["reason_code"], r["language"] if i % 3 else None, phone=str(9000000000 + i))
        began = time.monotonic()
        conv = agent.start(ndr, f"key{i}", "eval")
        replies = ["\n".join(agent.handle(conv["id"], text)) for text in r["customer_turns"]]
        delays.append((time.monotonic() - began) / max(1, len(replies)))
        if not replies:
            for _ in range(2):
                db.run("UPDATE conversations SET last_message_at = now() - interval '1 day' WHERE id=%s", conv["id"])
                worker.remind()
        conv = agent.get(conv["id"])
        read_by = db.rows("SELECT why FROM events WHERE conversation_id=%s AND kind='understood'", conv["id"])
        bad = judge(r["gold"], fake.shipments[ndr["awb"]], fake.writes(ndr["awb"]), replies, conv)
        if r["gold"]["action"] not in ("no_reply", "opt_out") and conv["lang"] != r["language"]:
            bad.append(f"replied in {conv['lang']}")
        results.append({"id": r["conversation_id"], "action": r["gold"]["action"], "language": r["language"],
                        "turns": r["customer_turns"], "problems": bad, "ai_inr": float(conv["ai_inr"]),
                        "ai_reads": sum("by ai" in e["why"] for e in read_by), "reads": len(read_by),
                        "bot_messages": db.one("SELECT count(*) AS n FROM messages WHERE conversation_id=%s AND sender='bot'", conv["id"])["n"]})
    good = [r for r in results if not r["problems"]]
    rescued = [r for r in good if r["action"] in ("reattempt", "address_update", "prepaid")]
    ai_cost, messages = sum(r["ai_inr"] for r in results), sum(r["bot_messages"] for r in results)
    print(f"\n{dataset}, {mode}: {len(good)} of {len(results)} correct ({100 * len(good) / len(results):.1f}%)")
    for field in ("action", "language"):
        total, ok = Counter(r[field] for r in results), Counter(r[field] for r in good)
        print("  " + ", ".join(f"{k} {ok[k]}/{total[k]}" for k in total))
    print(f"  AI read {sum(r['ai_reads'] for r in results)} of {sum(r['reads'] for r in results)} messages (the rest: rules)")
    cost = ai_cost + messages * config.WHATSAPP_INR
    print(f"  cost: AI Rs {ai_cost:.2f} + {messages} messages x Rs {config.WHATSAPP_INR} = Rs {cost:.2f}, "
          f"Rs {cost / max(1, len(rescued)):.2f} per rescued shipment ({len(rescued)} rescued)")
    print(f"  average time per reply {sum(delays) / len(delays):.2f}s")
    for r in results:
        if r["problems"]:
            print("  WRONG", r["id"], r["turns"][0], "->", "; ".join(r["problems"]))
    (HERE / f"results_{dataset}_{mode}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        server = pgserver.get_server(folder)
        db.connect(server.get_uri())
        main()
        db.pool.close()
        server.cleanup()
