"""The TMS is slow, breaks and loses replies. A parcel must still be booked exactly once."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import db, tms, worker


def booked(fake, c):
    return fake.writes(c.awb).count("reattempt")


@pytest.mark.parametrize("faults", [["lost"], ["lost", "lost"], ["500", "lost"], ["timeout"], ["429"], ["500", "500", "500"],
                                    ["lost", "500", "500", "500"]])
def test_saved_once_when_replies_are_lost(fake, chat, faults):
    c = chat()
    c("tomorrow evening")
    # the read before the write is fine; the faults hit the write and what follows
    real, seen = fake.handle, []

    def handle(request):
        if request.method == "POST" and not seen:
            seen.append(1)
            fake.faults = list(faults)
        return real(request)
    tms.http._transport.handler = handle
    reply = c("yes")
    assert "Done" in reply
    assert booked(fake, c) == 1
    keys = {k for method, path, k in fake.calls if method == "POST" and path.endswith("reattempt")}
    assert len(keys) == 1  # every retry used the same Idempotency-Key


def test_tms_down_is_said_honestly_and_finished_later(fake, chat):
    c = chat()
    c("tomorrow evening")
    fake.down = True
    reply = c("yes")
    assert "NOT saved yet" in reply and "Done" not in reply and c.row["status"] == "saving"
    fake.down = False
    db.run("UPDATE writes SET created_at = now() - interval '5 minutes'")
    worker.retry_pending(), worker.retry_pending()
    assert booked(fake, c) == 1 and c.row["status"] == "resolved"


def test_booking_made_by_someone_else_is_not_overwritten(fake, chat):
    c = chat()
    c("tomorrow evening")
    fake.shipments[c.awb]["next_attempt"] = {"date": "2026-12-30", "slot": "morning"}
    c("yes")
    assert booked(fake, c) == 0 and c.row["status"] == "needs_human"


def test_two_yes_at_the_same_time(fake, chat):
    c = chat()
    c("tomorrow evening")
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(c, ["yes"] * 5))
    assert booked(fake, c) == 1


def test_rate_limit_keeps_room_for_live_chats(fake, monkeypatch):
    monkeypatch.setattr(tms.time, "monotonic", lambda: 1000.0)
    waits = [tms._seconds_to_wait("k", tms.BACKGROUND_LIMIT) for _ in range(19)]
    assert waits[17] == 0 and waits[18] > 0                      # the poller stops at 18
    assert tms._seconds_to_wait("k", tms.LIMIT) == 0             # a live chat still gets through
    assert tms._seconds_to_wait("other", tms.LIMIT) == 0


def test_poller_reads_all_pages_and_never_starts_twice(fake):
    for n in range(120):
        fake.add(f"P{n}", phone=str(n))
    worker.poll_once(), worker.poll_once()
    assert db.one("SELECT count(*) AS n FROM conversations")["n"] == 120
    assert db.one("SELECT count(*) AS n FROM messages")["n"] == 120
