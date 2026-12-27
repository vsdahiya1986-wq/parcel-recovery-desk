"""The only place that changes the TMS.

Rule: save the write and its Idempotency-Key first, then send. Every retry uses the same key.
If the answer was lost, read the shipment back and compare.
"""
from psycopg.errors import UniqueViolation

from . import db
from .tms import Tms, TmsDown, TmsRejected

ROUNDS = 3


class SecondBooking(Exception):
    """This parcel already has a different booking. A person must decide."""


def event(conv_id, kind, detail="", why=""):
    db.run("INSERT INTO events (conversation_id, kind, detail, why) VALUES (%s,%s,%s,%s)", conv_id, kind, detail, why)


def save(conv, action, body):
    """Store the write before anything is sent. The same write asked twice returns the first row."""
    old = db.one("SELECT * FROM writes WHERE account_id=%s AND awb=%s AND action=%s AND status<>'failed' "
                 "ORDER BY id DESC LIMIT 1", conv["account_id"], conv["awb"], action)
    if old and old["body"] == body:
        return old
    try:
        row = db.one("INSERT INTO writes (conversation_id, account_id, awb, action, body) VALUES (%s,%s,%s,%s,%s) "
                     "RETURNING *", conv["id"], conv["account_id"], conv["awb"], action, body)
    except UniqueViolation:  # index one_booking_per_parcel
        raise SecondBooking
    event(conv["id"], "write_saved", action, "saved with its own key before sending, so a retry cannot double it")
    return row


def is_saved(action, body, shipment):
    """Does the TMS show what we wanted?"""
    if action == "reattempt":
        n = shipment.get("next_attempt") or {}
        return n.get("date") == body["date"] and n.get("slot") == body["slot"]
    if action == "address":
        a = shipment.get("address") or {}
        return all(a.get(k) == body[k] for k in ("line1", "landmark", "pincode"))
    if action == "payment-mode":
        return str(shipment.get("payment_mode", "")).upper().startswith("PREPAID")
    if action == "rto":
        return str(shipment.get("status", "")).upper().startswith("RTO")
    return shipment.get("opted_out") is True


def _finish(write, status, detail, why, error=None):
    db.run("UPDATE writes SET status=%s, error=%s, done_at=now() WHERE id=%s", status, error, write["id"])
    event(write["conversation_id"], "tms_" + status, detail, why)
    return status, error


def send(write, background=False):
    """Send one saved write. Returns (status, error): done, failed or pending."""
    if write["status"] == "done":
        return "done", None
    action, body, awb = write["action"], write["body"], write["awb"]
    tms = Tms(db.api_key_of(write["account_id"]), background)
    unsure = write["tries"] > 0  # an earlier try may have reached the TMS
    db.run("UPDATE writes SET tries = tries + 1 WHERE id=%s", write["id"])
    try:
        if action == "reattempt" or unsure:
            now = tms.shipment(awb)
            if is_saved(action, body, now):
                return _finish(write, "done", action, "the TMS already shows it, so nothing was sent again")
            if action == "reattempt" and now.get("next_attempt"):
                return _finish(write, "failed", action, "the TMS already has a different booking", "SECOND_BOOKING")
        for _ in range(1 if background else ROUNDS):
            rejected = None
            try:
                answer = tms.write(awb, action, body, write["idempotency_key"])
                unsure = unsure or tms.retried
                if not unsure and is_saved(action, body, answer):
                    return _finish(write, "done", action, "the TMS accepted it")
            except TmsDown:
                unsure = True
            except TmsRejected as e:
                rejected = e.code
                if not (unsure or tms.retried):
                    return _finish(write, "failed", action, f"the TMS said no: {e.code}", e.code)
            if is_saved(action, body, tms.shipment(awb)):
                return _finish(write, "done", action, "an answer was lost, so we read the shipment back: it is saved once")
            if rejected:
                return _finish(write, "failed", action, f"the TMS said no: {rejected}", rejected)
    except TmsDown:
        pass
    except TmsRejected as e:  # the read itself was refused, for example a wrong key
        return _finish(write, "failed", action, f"the TMS said no: {e.code}", e.code)
    event(write["conversation_id"], "tms_pending", action, "the TMS is not answering, we will retry with the same key")
    return "pending", None
