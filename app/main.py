"""Web server: eval hooks, webhook, customer chat and ops console."""
import hashlib
import hmac
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, BeforeValidator, Field

from . import agent, config, db, worker, writes
from .tms import Tms, TmsDown, TmsRejected, new_sandbox_key

PAGES = config.ROOT / "app" / "pages"


class HidePersonalData(logging.Filter):
    """Last safety net: we never log message text, and any long number is hidden anyway."""
    def filter(self, record):
        record.msg, record.args = re.sub(r"\d[\d\s-]{4,}\d", "[hidden]", record.getMessage()), ()
        return True


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
for handler in logging.getLogger().handlers:
    handler.addFilter(HidePersonalData())
logging.getLogger("httpx").setLevel(logging.WARNING)  # it would log URLs, and a URL can hold a pincode
log = logging.getLogger("web")


@asynccontextmanager
async def lifespan(app):
    if not (config.SECRET_KEY and config.ADMIN_PASSWORD):
        raise RuntimeError("Set SECRET_KEY and ADMIN_PASSWORD")
    db.connect()
    config.TMS_API_KEY = config.TMS_API_KEY or db.own_tms_key(new_sandbox_key)
    worker.start()
    yield


app = FastAPI(title="Parcel Recovery Desk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.monotonic()
    response = await call_next(request)
    route = getattr(request.scope.get("route"), "path", "?")  # the pattern only, so no ids and no text
    log.info("%s %s %s in %dms", request.method, route, response.status_code, (time.monotonic() - started) * 1000)
    return response


@app.get("/health")
def health():
    db.one("SELECT 1 AS ok")
    return {"ok": True}


def clean_text(value):
    """Postgres cannot store a zero byte or half an emoji, so we drop them."""
    return re.sub("[\x00\ud800-\udfff]", "", value) if isinstance(value, str) else value


Clean = Annotated[str, BeforeValidator(clean_text)]


class Text(BaseModel):
    text: Clean = Field(max_length=2000)


# ---------- automated test hooks ----------

class EvalStart(BaseModel):
    awb: str = Field(pattern=r"^[A-Za-z0-9_-]{3,60}$")
    tms_api_key: str = Field(min_length=5, max_length=200, pattern=r"^[!-~]+$")


def eval_enabled():
    if not config.EVAL_HOOKS:
        raise HTTPException(404)


@app.post("/api/eval/conversations", dependencies=[Depends(eval_enabled)])
def eval_start(body: EvalStart):
    try:
        ndr = Tms(body.tms_api_key).ndr(body.awb)
    except TmsDown:
        raise HTTPException(503, "TMS is not answering, please try again")
    except TmsRejected as e:
        raise HTTPException(400, f"TMS refused: {e.code}")
    if not ndr:
        raise HTTPException(404, "No NDR for this awb")
    conv = agent.start(ndr, body.tms_api_key, "eval")
    return {"conversation_id": str(conv["id"]), "messages": bot_messages(conv["id"])}


@app.post("/api/eval/conversations/{conv_id}/messages", dependencies=[Depends(eval_enabled)])
def eval_message(conv_id: UUID, body: Text):
    find(conv_id)
    return {"messages": [{"text": t} for t in agent.handle(conv_id, body.text)]}


def bot_messages(conv_id):
    return db.rows("SELECT text FROM messages WHERE conversation_id=%s AND sender<>'customer' ORDER BY id", conv_id)


def find(conv_id):
    conv = agent.get(conv_id)
    if not conv:
        raise HTTPException(404, "No such conversation")
    return conv


# ---------- TMS webhook ----------

@app.post("/webhooks/tms")
def webhook(body: dict):
    """We take only the awb from the call and read the NDR from the TMS, so a fake call can do nothing."""
    data = body.get("data") or body.get("ndr") or body
    awb = str(data.get("awb") or "") if isinstance(data, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,60}", awb):
        raise HTTPException(422, "no awb")
    account = db.account_for(config.TMS_API_KEY)
    if not db.one("SELECT 1 AS x FROM conversations WHERE account_id=%s AND awb=%s", account, awb):
        ndr = Tms(config.TMS_API_KEY, background=True).ndr(awb)
        if ndr and ndr.get("status", "open") == "open":
            agent.start(ndr, config.TMS_API_KEY, "webhook")
    return {"ok": True}


# ---------- customer chat (the link holds a random id) ----------

@app.get("/c/{conv_id}")
def chat_page(conv_id: UUID):
    find(conv_id)
    return FileResponse(PAGES / "chat.html")


@app.get("/api/chat/{conv_id}")
def chat_read(conv_id: UUID):
    conv = find(conv_id)
    return {"brand": conv["brand"], "messages": db.rows(
        "SELECT sender, text, at FROM messages WHERE conversation_id=%s ORDER BY id", conv_id)}


@app.post("/api/chat/{conv_id}")
def chat_write(conv_id: UUID, body: Text):
    find(conv_id)
    if not body.text.strip():
        raise HTTPException(422, "empty message")
    agent.handle(conv_id, body.text)
    return {"ok": True}


# ---------- ops console ----------

COOKIE_SECONDS = 12 * 3600
_wrong_logins = []


def sign(expires):
    key = (config.SECRET_KEY + config.ADMIN_PASSWORD).encode()
    return f"{expires}.{hmac.new(key, str(expires).encode(), hashlib.sha256).hexdigest()}"


def ops_only(request: Request):
    cookie = request.cookies.get("session", "")
    expires = cookie.split(".")[0]
    if not (re.fullmatch(r"[0-9]{1,12}", expires) and int(expires) > time.time()
            and hmac.compare_digest(cookie.encode(errors="replace"), sign(int(expires)).encode())):
        raise HTTPException(401, "Please log in")


class Login(BaseModel):
    password: Clean = Field(max_length=200)


@app.get("/")
def home():
    return RedirectResponse("/console")


@app.get("/console")
def console_page():
    return FileResponse(PAGES / "console.html")


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    now = time.time()
    _wrong_logins[:] = [t for t in _wrong_logins if now - t < 60]
    if len(_wrong_logins) >= 10:
        raise HTTPException(429, "Too many tries. Wait a minute.")
    if not hmac.compare_digest(body.password.encode(), config.ADMIN_PASSWORD.encode()):
        _wrong_logins.append(now)
        raise HTTPException(401, "Wrong password")
    response.set_cookie("session", sign(int(now) + COOKIE_SECONDS), max_age=COOKIE_SECONDS, httponly=True,
                        samesite="strict", secure=config.PUBLIC_URL.startswith("https"))
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


ops = [Depends(ops_only)]


@app.get("/api/ops/conversations", dependencies=ops)
def ops_list(status: str = "", reason: str = "", brand: str = "", source: str = "",
             q: str = Query("", max_length=60), page: int = Query(1, ge=1, le=100000)):
    where, params = ["true"], []
    for column, value in (("status", status), ("reason", reason), ("brand", brand), ("source", source)):
        if value := clean_text(value):
            where.append(f"c.{column}=%s")
            params.append(value)
    if status == "replied":
        where[1], params[0] = "c.customer_replied=%s", True
    if q := clean_text(q).strip():
        where.append("c.awb ILIKE %s")
        params.append("%" + re.sub(r"([\\%_])", r"\\\1", q) + "%")
    where = " AND ".join(where)
    total = db.one(f"SELECT count(*) AS n FROM conversations c WHERE {where}", *params)["n"]
    items = db.rows(
        f"""SELECT c.id, c.awb, c.brand, c.reason, c.lang, c.status, c.human, c.outcome, c.source, c.last_message_at,
            c.ndr->'customer'->>'name' AS name,
            (SELECT text FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_text
            FROM conversations c WHERE {where}
            ORDER BY (c.status='needs_human' AND c.customer_replied) DESC, c.customer_replied DESC,
            c.last_message_at DESC NULLS LAST LIMIT 50 OFFSET %s""", *params, (page - 1) * 50)
    return {"total": total, "items": items}


@app.get("/api/ops/conversations/{conv_id}", dependencies=ops)
def ops_detail(conv_id: UUID):
    conv = find(conv_id)
    ndr = conv["ndr"]
    return {
        **{k: conv[k] for k in ("id", "awb", "brand", "reason", "lang", "status", "human", "outcome", "source", "ai_inr")},
        "name": ndr["customer"].get("name"), "phone": "******" + conv["phone"][-4:], "address": ndr.get("address"),
        "remark": ndr.get("courier_remark"), "amount": ndr.get("cod_amount"), "attempt_no": ndr.get("attempt_no"),
        "opted_out": agent.is_opted_out(conv),
        "messages": db.rows("SELECT sender, text, at FROM messages WHERE conversation_id=%s ORDER BY id", conv_id),
        "events": db.rows("SELECT kind, detail, why, at FROM events WHERE conversation_id=%s ORDER BY id", conv_id),
        "writes": db.rows("SELECT action, body, status, tries, error, idempotency_key, created_at, done_at FROM writes "
                          "WHERE conversation_id=%s ORDER BY id", conv_id)}


class Takeover(BaseModel):
    on: bool


@app.post("/api/ops/conversations/{conv_id}/takeover", dependencies=ops)
def ops_takeover(conv_id: UUID, body: Takeover):
    with agent.lock(conv_id):
        conv = find(conv_id)
        agent.update(conv, human=body.on)
        writes.event(conv_id, "human_takeover" if body.on else "bot_resumed", "",
                     "an ops person took over, the bot is silent" if body.on else "the ops person gave the chat back to the bot")
    return {"ok": True}


@app.post("/api/ops/conversations/{conv_id}/messages", dependencies=ops)
def ops_send(conv_id: UUID, body: Text):
    with agent.lock(conv_id):
        conv = find(conv_id)
        if not body.text.strip():
            raise HTTPException(422, "empty message")
        if not conv["human"]:
            raise HTTPException(409, "Take over the chat first")
        if not agent.send_message(conv, body.text, sender="ops"):
            raise HTTPException(409, "This customer said STOP. We must not message them.")
    return {"ok": True}


@app.get("/api/ops/metrics", dependencies=ops)
def ops_metrics(source: str = ""):
    saved = "(outcome LIKE '%%reattempt%%' OR outcome LIKE '%%address%%' OR outcome LIKE '%%payment-mode%%')"
    m = db.one(f"""SELECT count(*) AS total, count(first_message_at) AS contacted,
        count(*) FILTER (WHERE customer_replied) AS replied,
        count(resolved_at) AS resolved, count(*) FILTER (WHERE resolved_at IS NOT NULL AND {saved}) AS rescued,
        count(*) FILTER (WHERE outcome='rto') AS returned,
        count(*) FILTER (WHERE status='needs_human') AS needs_human, count(*) FILTER (WHERE human) AS taken_over,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - first_message_at) / 60)
          FILTER (WHERE resolved_at IS NOT NULL) AS median_minutes,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_message_at - created_at) / 60)
          AS first_message_minutes,
        COALESCE(sum(ai_inr), 0) AS ai_inr FROM conversations WHERE %s='' OR source=%s""", source, source)
    all_sent = db.one("SELECT count(*) AS n FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                      "WHERE m.sender<>'customer' AND (%s='' OR c.source=%s)", source, source)["n"]
    pending = db.one("SELECT count(*) AS n FROM writes WHERE status='pending'")["n"]
    cost = float(m["ai_inr"]) + all_sent * config.WHATSAPP_INR
    return {**m, "pending_writes": pending, "messages_sent": all_sent, "cost_inr": cost,
            "rescued_pct": 100 * m["rescued"] / m["replied"] if m["replied"] else None,
            "cost_per_rescue": cost / m["rescued"] if m["rescued"] else None}


class TestNdr(BaseModel):
    reason_code: Literal["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY", "CUSTOMER_REFUSED"]
    language: Literal["en", "hinglish", "hi", "ta"] | None = None


@app.post("/api/ops/test-ndr", dependencies=ops)
def ops_test_ndr(body: TestNdr):
    """Make a real test NDR in the TMS sandbox and start its chat."""
    try:
        ndr = Tms(config.TMS_API_KEY).call("POST", "/v1/sandbox/ndr", {**body.model_dump(), "customer_name": "Test Customer"})
    except TmsDown:
        raise HTTPException(503, "The TMS is not answering right now. Please try again in a minute.")
    # The sandbox gives every test parcel the same phone. With our own number, a STOP in one test does not silence the next.
    phone = f"90000{secrets.randbelow(100000):05d}"
    ndr["customer"]["phone"] = phone
    conv = agent.start(ndr, config.TMS_API_KEY, "test")
    with agent.lock(conv["id"]):
        conv = agent.get(conv["id"])
        if conv["phone"] != phone:  # the webhook was faster than this request
            agent.update(conv, phone=phone, source="test", status="active")
            if not conv["first_message_at"]:
                agent.greet(conv)
    return {"id": str(conv["id"])}
