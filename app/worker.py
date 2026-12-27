"""Background jobs, in two threads: finding new NDRs, and looking after open chats."""
import logging
import threading
import time

from . import agent, config, db, writes
from .replies import say
from .tms import Tms

log = logging.getLogger("worker")


def poll_once():
    """Read every open NDR, last page first because new ones are added at the end.

    The webhook is faster but drops events, so this is the safety net.
    """
    tms = Tms(config.TMS_API_KEY, background=True)
    account = db.account_for(config.TMS_API_KEY)
    known = {r["ndr_id"] for r in db.rows("SELECT ndr_id FROM conversations WHERE account_id=%s", account)}
    first = tms.ndr_page(1)
    for page in range(-(-first["total"] // first["per_page"]), 0, -1):
        for ndr in (first if page == 1 else tms.ndr_page(page))["data"]:
            if ndr["ndr_id"] not in known:
                agent.start(ndr, config.TMS_API_KEY, "poll")


def retry_pending():
    """Finish writes that the TMS did not answer. The Idempotency-Key stays the same."""
    for row in db.rows("SELECT DISTINCT conversation_id AS id FROM writes WHERE status='pending' "
                       "AND created_at < now() - interval '1 minute' LIMIT 50"):
        with agent.lock(row["id"]):
            conv, result = agent.get(row["id"]), "done"
            for write in db.rows("SELECT * FROM writes WHERE conversation_id=%s AND status='pending' ORDER BY id", row["id"]):
                result, error = writes.send(write, background=True)
                if result != "done":
                    break
            if result == "pending":
                continue
            lang = conv["lang"]
            if result == "failed":
                agent.update(conv, status="needs_human")
                writes.event(conv["id"], "handed_to_ops", "", f"a late write was refused: {error}")
                agent.send_message(conv, say("to_human", lang))
            elif conv["status"] == "saving":
                agent.mark_resolved(conv)
                agent.send_message(conv, say("already_done", lang))


def remind():
    """No reply: one reminder, then the chat goes to the ops team."""
    quiet = db.rows("SELECT id FROM conversations WHERE status='active' AND NOT human "
                    "AND last_message_at < now() - make_interval(mins => %s) LIMIT 200", config.REMINDER_MINUTES)
    for row in quiet:
        with agent.lock(row["id"]):
            conv = agent.get(row["id"])
            if conv["status"] != "active" or conv["human"]:
                continue
            if conv["reminded_at"] is None:
                agent.send_message(conv, say("reminder", conv["lang"], **agent.values(conv)))
                db.run("UPDATE conversations SET reminded_at=now() WHERE id=%s", conv["id"])
                writes.event(conv["id"], "reminder_sent", "", f"no reply for {config.REMINDER_MINUTES} minutes; we remind only once")
            else:
                agent.update(conv, status="needs_human", outcome="no_reply")
                writes.event(conv["id"], "handed_to_ops", "", "still no reply after one reminder")


def _forever(job, seconds):
    while True:
        try:
            job()
        except Exception as e:  # one bad round must not stop the worker; log the type only, never personal data
            log.error("%s failed: %s", job.__name__, type(e).__name__)
        time.sleep(seconds)


def register_webhook():
    Tms(config.TMS_API_KEY, background=True).call("POST", "/v1/webhooks", {"url": f"{config.PUBLIC_URL}/webhooks/tms"})


def start():
    def care():
        retry_pending()
        remind()
    threading.Thread(target=_forever, args=(care, 30), daemon=True).start()
    if config.TMS_API_KEY:
        threading.Thread(target=_forever, args=(poll_once, config.POLL_SECONDS), daemon=True).start()
        if config.PUBLIC_URL:
            threading.Thread(target=register_webhook, daemon=True).start()
