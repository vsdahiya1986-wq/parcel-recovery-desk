"""Runs the app on this computer with a private Postgres: python evals/run_local.py [port]"""
import os
import sys
from pathlib import Path

import pgserver
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
data = Path(os.environ.get("LOCAL_DB_DIR") or Path.home() / ".parcel-recovery-db")
os.environ["DATABASE_URL"] = pgserver.get_server(data).get_uri()
uvicorn.run("app.main:app", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8000, access_log=False)
