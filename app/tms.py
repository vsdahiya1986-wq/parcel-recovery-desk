"""TMS client: rate limit per key, retries with backoff, paging. It knows nothing about chats."""
import logging
import random
import threading
import time
from collections import defaultdict, deque

import httpx

from . import config

log = logging.getLogger("tms")
http = httpx.Client(base_url=config.TMS_BASE_URL, timeout=6)
sleep = time.sleep  # tests replace this

LIMIT = 30             # TMS allows 30 requests a minute per key
BACKGROUND_LIMIT = 18  # the poller may use only this many, so live chats never wait behind it


class TmsRejected(Exception):
    """A clear 4xx answer. Trying again will not help."""
    def __init__(self, status, code):
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


class TmsDown(Exception):
    """No clear answer. The write may or may not have been saved."""


_calls = defaultdict(deque)
_lock = threading.Lock()


def _seconds_to_wait(key, limit):
    """Return 0 and count the call if there is room, else how long to wait."""
    with _lock:
        calls, now = _calls[key], time.monotonic()
        while calls and now - calls[0] > 60:
            calls.popleft()
        if len(calls) < limit:
            calls.append(now)
            return 0
        return 60 - (now - calls[-limit]) + 0.05


class Tms:
    def __init__(self, api_key, background=False):
        self.key = api_key
        self.limit = BACKGROUND_LIMIT if background else LIMIT
        self.patience = 300 if background else 45  # most seconds one call may take
        self.retried = False  # did the last call need more than one try?

    def call(self, method, path, body=None, idempotency_key=None, tries=5):
        headers = {"Authorization": f"Bearer {self.key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = str(idempotency_key)
        deadline = time.monotonic() + self.patience
        self.retried, problem = False, "rate limit"

        def pause(seconds):
            if time.monotonic() + seconds > deadline:
                raise TmsDown(problem)
            sleep(seconds)

        for attempt in range(tries):
            while wait := _seconds_to_wait(self.key, self.limit):
                pause(wait)
            backoff = 0.4 * 2 ** attempt + random.random() * 0.2
            try:
                r = http.request(method, path, json=body, headers=headers)
            except httpx.TransportError as e:
                problem = type(e).__name__
            else:
                if r.status_code < 400:
                    try:
                        return r.json()
                    except ValueError:
                        problem = "broken answer"
                elif r.status_code == 429:
                    problem = "429"
                    backoff = float(r.headers.get("Retry-After") or backoff)
                elif r.status_code >= 500:
                    problem = str(r.status_code)
                else:
                    try:
                        code = r.json()["error"]["code"]
                    except (ValueError, KeyError, TypeError):
                        code = "UNKNOWN"
                    raise TmsRejected(r.status_code, code)
            self.retried = True
            log.warning("TMS %s failed (%s), try %d", method, problem, attempt + 1)
            if attempt < tries - 1:
                pause(backoff)
        raise TmsDown(problem)

    def ndr(self, awb):
        found = self.call("GET", f"/v1/ndr?awb={awb}")["data"]
        return found[0] if found else None

    def ndr_page(self, page):
        return self.call("GET", f"/v1/ndr?status=open&page={page}&per_page=50")

    def shipment(self, awb):
        return self.call("GET", f"/v1/shipments/{awb}")

    def pincode_ok(self, pincode):
        return self.call("GET", f"/v1/pincodes/{pincode}")["serviceable"]

    def write(self, awb, action, body, idempotency_key):
        return self.call("POST", f"/v1/shipments/{awb}/{action}", body, idempotency_key, tries=2)


def new_sandbox_key():
    return Tms("sign-up").call("POST", "/v1/sandbox/tenants", {"name": "parcel-recovery-desk"})["api_key"]
