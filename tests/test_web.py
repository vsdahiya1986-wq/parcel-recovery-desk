"""Eval hooks, console login, takeover, and personal data in prompts and logs."""
import io
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app import address, config, db, main, tms, understand


@pytest.fixture
def web(fake):
    return TestClient(main.app)  # without "with", so the background threads do not start


@pytest.fixture
def ops(web):
    assert web.post("/api/login", json={"password": "test-password"}).status_code == 200
    return web


def begin(web, fake, **more):
    fake.add("AWB900", **more)
    r = web.post("/api/eval/conversations", json={"awb": "AWB900", "tms_api_key": "their-key"}).json()
    return r["conversation_id"], r["messages"]


def test_eval_hooks(web, fake):
    cid, messages = begin(web, fake)
    assert "Kurta" in messages[0]["text"]
    url = f"/api/eval/conversations/{cid}/messages"
    web.post(url, json={"text": "tomorrow evening"})
    assert "Done" in web.post(url, json={"text": "yes"}).json()["messages"][0]["text"]
    assert fake.writes("AWB900") == ["reattempt"]
    assert "their-key" not in db.one("SELECT string_agg(secret, ' ') AS s FROM accounts")["s"]  # keys are encrypted


def test_eval_hooks_can_be_switched_off(web, fake, monkeypatch):
    monkeypatch.setattr(config, "EVAL_HOOKS", False)
    assert web.post("/api/eval/conversations", json={"awb": "AWB900", "tms_api_key": "their-key"}).status_code == 404


def test_console_needs_login(web):
    for path in ("/api/ops/conversations", "/api/ops/metrics"):
        assert web.get(path).status_code == 401
    assert web.post("/api/login", json={"password": "wrong"}).status_code == 401
    web.cookies.set("session", "9999999999.fake")
    assert web.get("/api/ops/metrics").status_code == 401


def test_takeover_silences_the_bot(ops, fake):
    cid, _ = begin(ops, fake)
    url = f"/api/ops/conversations/{cid}"
    assert ops.post(url + "/messages", json={"text": "hi"}).status_code == 409  # take over first
    ops.post(url + "/takeover", json={"on": True})
    assert ops.post(url + "/messages", json={"text": "Hi, Ritu here"}).status_code == 200
    said = ops.post(f"/api/eval/conversations/{cid}/messages", json={"text": "tomorrow evening"}).json()
    assert said == {"messages": []}
    ops.post(url + "/takeover", json={"on": False})
    assert ops.post(f"/api/eval/conversations/{cid}/messages", json={"text": "tomorrow evening"}).json()["messages"]


def test_console_cannot_message_after_stop(ops, fake):
    cid, _ = begin(ops, fake)
    ops.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP"})
    ops.post(f"/api/ops/conversations/{cid}/takeover", json={"on": True})
    r = ops.post(f"/api/ops/conversations/{cid}/messages", json={"text": "please reconsider"})
    assert r.status_code == 409 and "STOP" in r.json()["detail"]


def test_metrics_and_filters(ops, fake):
    cid, _ = begin(ops, fake)
    for text in ("tomorrow evening", "yes"):
        ops.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
    m = ops.get("/api/ops/metrics").json()
    assert (m["contacted"], m["resolved"], m["rescued"], m["rescued_pct"]) == (1, 1, 1, 100)
    assert m["cost_per_rescue"] == pytest.approx(3 * 0.115)
    for query, count in (("status=resolved", 1), ("status=replied", 1), ("status=active", 0), ("q=awb9", 1), ("brand=boAt", 0),
                         ("status=resolved&reason=CUSTOMER_NOT_REACHABLE&brand=Plum", 1)):
        assert ops.get("/api/ops/conversations?" + query).json()["total"] == count, query
    kinds = [e["kind"] for e in ops.get(f"/api/ops/conversations/{cid}").json()["events"]]
    assert kinds == ["ndr_received", "contacted", "understood", "asked_to_confirm", "understood", "confirmed",
                     "write_saved", "tms_done", "resolved"]


def test_webhook_starts_a_chat(web, fake):
    fake.add("AWB901")
    assert web.post("/webhooks/tms", json={"event": "ndr.created", "data": {"awb": "AWB901"}}).status_code == 200
    assert db.one("SELECT source FROM conversations WHERE awb='AWB901'")["source"] == "webhook"
    assert web.post("/webhooks/tms", json={"awb": "../secrets"}).status_code == 422


PRIVATE = ["Asha", "9812345678", "98123", "Flat 302", "Shanti", "SBI ATM", "560038", "Gandhi", "asha@mail.com"]


@pytest.mark.parametrize("text", [
    "This is Asha, 9812345678. Address is wrong: Flat 302, Shanti Apartments, near SBI ATM, pincode 560038. Come tomorrow evening",
    "asha here, +91 98123 45678, mail asha@mail.com, I live in Gandhi Nagar, come tomorrow evening"])
def test_no_personal_data_in_ai_prompt_or_logs(web, fake, monkeypatch, text):
    prompts, logs = [], io.StringIO()

    def ai(request):
        prompts.append(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"language": "en", "intents": ["reschedule"], "day": "tomorrow", "slot": "evening"})}}]})
    monkeypatch.setattr(understand, "http", httpx.Client(transport=httpx.MockTransport(ai)))
    monkeypatch.setattr(config, "AI_API_KEY", "x")
    monkeypatch.setattr(config, "AI_BASE_URL", "http://ai.test")
    handler = logging.StreamHandler(logs)
    handler.addFilter(main.HidePersonalData())
    logging.getLogger().addHandler(handler)
    cid, _ = begin(web, fake, name="Asha Rao")
    fake.faults = ["500"]
    web.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
    logging.getLogger("x").warning("safety net: 9812345678 and 560038")
    logging.getLogger().removeHandler(handler)
    assert prompts and logs.getvalue()
    message = json.loads(json.loads(prompts[0])["messages"][1]["content"])["message"]
    for secret in PRIVATE:
        assert secret.lower() not in message.lower(), message
        assert secret.lower() not in logs.getvalue().lower()


def test_own_tms_key_is_made_only_once(fake):
    made = []
    create = lambda: made.append(1) or f"key-{len(made)}"
    assert db.own_tms_key(create) == db.own_tms_key(create) == "key-1"


def test_a_stop_in_one_test_chat_does_not_silence_the_next(ops, fake, monkeypatch):
    count = iter(range(9))
    make = lambda self, *a, **k: fake.add(f"TEST{next(count)}", phone="9167021521")
    monkeypatch.setattr(tms.Tms, "call", lambda self, method, path, *a, **k: make(self) if path == "/v1/sandbox/ndr"
                        else {"opted_out": True, "timeline": []})
    first = ops.post("/api/ops/test-ndr", json={"reason_code": "ADDRESS_ISSUE", "language": "ta"}).json()["id"]
    ops.post(f"/api/chat/{first}", json={"text": "STOP"})
    second = ops.post("/api/ops/test-ndr", json={"reason_code": "COD_NOT_READY", "language": None}).json()["id"]
    assert len(ops.get(f"/api/chat/{second}").json()["messages"]) == 1
    assert ops.post("/api/ops/test-ndr", json={"reason_code": "WRONG"}).status_code == 422


def test_strange_input_never_crashes_the_server(ops, chat):
    c = chat()
    for text in ("a\x00b", "\\ud83d", "<script>alert(1)</script>", "'; DROP TABLE messages; --", "9" * 2000, "👍" * 500, "\n\n", "%s {name} \\1"):
        raw = '{"text": "%s"}' % text if text == "\\ud83d" else __import__("json").dumps({"text": text})
        for url in (f"/api/chat/{c.id}", f"/api/eval/conversations/{c.id}/messages"):
            assert ops.post(url, content=raw, headers={"Content-Type": "application/json"}).status_code in (200, 422), text
    for body in ({}, {"text": None}, {"text": 5}, {"text": "x" * 2001}, []):
        assert ops.post(f"/api/chat/{c.id}", json=body).status_code == 422
    assert ops.post("/api/eval/conversations", json={"awb": "AWB1", "tms_api_key": "bad key\nX: 1"}).status_code == 422
    assert ops.post("/api/eval/conversations", json={"awb": "../x", "tms_api_key": "eval-key"}).status_code == 422
    assert ops.get("/api/ops/conversations", params={"q": "\x00"}).status_code == 200
    assert ops.get("/api/ops/conversations", params={"q": "%"}).json()["total"] == 0
    assert ops.get("/api/ops/conversations", params={"page": 10 ** 30}).status_code == 422
    assert ops.get("/api/chat/not-an-id").status_code == 422
    for cookie in ("x", "9999999999.bad", "99999999999999999999999.a"):
        assert ops.get("/api/ops/metrics", headers={"Cookie": f"session={cookie}"}, cookies=None).status_code in (200, 401)
