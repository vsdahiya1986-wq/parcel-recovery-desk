import os
import tempfile
from datetime import datetime

import httpx
import pytest

os.environ.update(SECRET_KEY="test-secret", ADMIN_PASSWORD="test-password", EVAL_HOOKS="1", AI_API_KEY="", TMS_API_KEY="own-key",
                  PUBLIC_URL="", TMS_BASE_URL="http://tms.test")

from app import agent, config, db, main, tms, worker  # noqa: E402
from tests.fake_tms import FakeTms  # noqa: E402


@pytest.fixture(scope="session")
def database():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        db.connect(url)
        yield
    else:  # a real, private Postgres that lives only during the tests
        import pgserver
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            server = pgserver.get_server(folder)
            db.connect(server.get_uri())
            yield
            db.pool.close()
            server.cleanup()


class Clock:
    def __init__(self, monkeypatch):
        self.patch = monkeypatch
        self.set(2026, 12, 28, 9)  # a Monday morning

    def set(self, *parts):
        moment = datetime(*parts, tzinfo=config.IST)
        self.patch.setattr(config, "now_ist", lambda: moment)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def fake(database, monkeypatch, clock):
    db.run("TRUNCATE accounts, conversations, messages, events, writes, optouts CASCADE")
    server = FakeTms()
    monkeypatch.setattr(tms, "http", httpx.Client(base_url="http://tms.test", transport=server.transport()))
    monkeypatch.setattr(tms, "sleep", lambda seconds: None)
    tms._calls.clear()
    return server


class Chat:
    def __init__(self, ndr, key):
        self.awb = ndr["awb"]
        self.id = agent.start(ndr, key, "eval")["id"]
        self.key = key

    def __call__(self, text):
        return "\n".join(agent.handle(self.id, text))

    @property
    def row(self):
        return agent.get(self.id)

    def opening(self):
        return main.bot_messages(self.id)[0]["text"]


@pytest.fixture
def chat(fake):
    count = iter(range(1, 999))

    def make(reason="CUSTOMER_NOT_REACHABLE", language="en", key="eval-key", phone=None, **more):
        n = next(count)
        return Chat(fake.add(f"AWB{n}", reason, language, phone or f"90000000{n:02d}", **more), key)
    return make
