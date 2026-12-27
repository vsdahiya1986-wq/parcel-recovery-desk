"""Postgres tables and three tiny query helpers."""
import base64
import hashlib

from cryptography.fernet import Fernet
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config

SCHEMA = """
-- one row per TMS key; the key itself is encrypted
CREATE TABLE IF NOT EXISTS accounts (
  id text PRIMARY KEY, secret text NOT NULL);

-- one row per NDR = one chat
CREATE TABLE IF NOT EXISTS conversations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  account_id text NOT NULL REFERENCES accounts(id),
  awb text NOT NULL, ndr_id text NOT NULL, brand text, reason text,
  ndr jsonb NOT NULL, phone text, source text NOT NULL,
  lang text NOT NULL DEFAULT 'en',
  status text NOT NULL DEFAULT 'active',   -- active, resolved, needs_human, closed, opted_out
  lang_chosen boolean NOT NULL DEFAULT false,  -- the customer asked for this language, so we keep it
  human boolean NOT NULL DEFAULT false,    -- true = a person took over, the bot is silent
  confirming boolean NOT NULL DEFAULT false,
  draft jsonb NOT NULL DEFAULT '{}',       -- what the customer asked for, not written yet
  outcome text,
  ai_inr numeric NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  first_message_at timestamptz, last_message_at timestamptz,
  reminded_at timestamptz, customer_replied boolean NOT NULL DEFAULT false,
  resolved_at timestamptz,
  UNIQUE (account_id, ndr_id));
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS lang_chosen boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS messages (
  id bigserial PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversations(id),
  sender text NOT NULL, text text NOT NULL, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conversation_id, id);

-- the timeline: what happened and why
CREATE TABLE IF NOT EXISTS events (
  id bigserial PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversations(id),
  kind text NOT NULL, detail text NOT NULL DEFAULT '', why text NOT NULL DEFAULT '',
  at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS events_conv ON events(conversation_id, id);

-- every TMS write is saved here BEFORE it is sent
CREATE TABLE IF NOT EXISTS writes (
  id bigserial PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversations(id),
  account_id text NOT NULL, awb text NOT NULL, action text NOT NULL, body jsonb NOT NULL,
  idempotency_key uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
  status text NOT NULL DEFAULT 'pending',  -- pending, done, failed
  tries int NOT NULL DEFAULT 0, error text,
  created_at timestamptz NOT NULL DEFAULT now(), done_at timestamptz);
-- the database itself refuses a second booking for one parcel
CREATE UNIQUE INDEX IF NOT EXISTS one_booking_per_parcel
  ON writes(account_id, awb) WHERE action = 'reattempt' AND status <> 'failed';

CREATE TABLE IF NOT EXISTS optouts (
  account_id text NOT NULL, phone text NOT NULL, at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (account_id, phone));
"""

pool = None


def connect(url=None):
    global pool
    pool = ConnectionPool(url or config.DATABASE_URL, min_size=1, max_size=12, open=True,
                          check=ConnectionPool.check_connection,
                          kwargs={"row_factory": dict_row, "autocommit": True})
    with pool.connection() as c:
        c.execute(SCHEMA)


def _params(params):
    return [Jsonb(p) if isinstance(p, (dict, list)) else p for p in params]


def rows(sql, *params):
    with pool.connection() as c:
        return c.execute(sql, _params(params)).fetchall()


def one(sql, *params):
    with pool.connection() as c:
        return c.execute(sql, _params(params)).fetchone()


def run(sql, *params):
    with pool.connection() as c:
        return c.execute(sql, _params(params)).rowcount


def _fernet():
    digest = hashlib.sha256(config.SECRET_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def account_for(api_key):
    """Save a TMS key (encrypted) and return its short id."""
    account_id = hashlib.sha256(api_key.encode()).hexdigest()[:16]
    run("INSERT INTO accounts VALUES (%s, %s) ON CONFLICT DO NOTHING",
        account_id, _fernet().encrypt(api_key.encode()).decode())
    return account_id


def api_key_of(account_id):
    secret = one("SELECT secret FROM accounts WHERE id = %s", account_id)["secret"]
    return _fernet().decrypt(secret.encode()).decode()


def own_tms_key(create):
    """Our own TMS key: made once with create(), then kept encrypted under the id 'own'."""
    if not one("SELECT 1 AS x FROM accounts WHERE id='own'"):
        run("INSERT INTO accounts VALUES ('own', %s) ON CONFLICT DO NOTHING", _fernet().encrypt(create().encode()).decode())
    return api_key_of("own")
