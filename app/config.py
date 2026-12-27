"""All settings come from environment variables (see .env.example)."""
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")


def _load_dotenv():
    """Local development only: read .env without overriding real env variables."""
    file = ROOT / ".env"
    if file.exists():
        for line in file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()
env = os.environ.get

DATABASE_URL = env("DATABASE_URL", "")
SECRET_KEY = env("SECRET_KEY", "")            # signs login cookies, encrypts stored TMS keys
ADMIN_PASSWORD = env("ADMIN_PASSWORD", "")
PUBLIC_URL = env("PUBLIC_URL", env("RENDER_EXTERNAL_URL", "")).rstrip("/")

TMS_BASE_URL = env("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net")
TMS_API_KEY = env("TMS_API_KEY", "")          # our own key, used by the poller
EVAL_HOOKS = env("EVAL_HOOKS", "0") == "1"

AI_BASE_URL = env("AI_BASE_URL", "").rstrip("/")
AI_API_KEY = env("AI_API_KEY", "")
AI_MODELS = env("AI_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",")  # tried in this order
AI_TIMEOUT = float(env("AI_TIMEOUT", "6"))
AI_USD_IN = float(env("AI_USD_PER_M_INPUT", "0.30"))
AI_USD_OUT = float(env("AI_USD_PER_M_OUTPUT", "2.50"))
USD_INR = float(env("USD_INR", "95"))
WHATSAPP_INR = float(env("WHATSAPP_INR", "0.115"))

POLL_SECONDS = int(env("POLL_SECONDS", "120"))
REMINDER_MINUTES = int(env("REMINDER_MINUTES", "120"))

BRANDS = json.loads((ROOT / "brands.json").read_text(encoding="utf-8"))


def brand_config(brand):
    return {**BRANDS["default"], **BRANDS.get(brand, {})}


def now_ist():
    return datetime.now(IST)
