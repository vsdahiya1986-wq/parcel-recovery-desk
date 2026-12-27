"""A small copy of the TMS for tests. It can break in the same ways as the real one."""
import json
from datetime import date

import httpx

UNSERVED = {"999999", "110001"}


class FakeTms:
    def __init__(self):
        self.shipments, self.seen, self.calls = {}, {}, []
        self.faults = []  # used one per request: "500", "429", "timeout", "lost" (saves, then loses the reply)
        self.down = False

    def add(self, awb, reason="CUSTOMER_NOT_REACHABLE", language="en", phone="9000000001", brand="Plum", name="Asha Rao"):
        self.shipments[awb] = {
            "ndr": {"ndr_id": "N" + awb, "awb": awb, "brand": brand, "reason_code": reason, "courier_remark": "remark",
                    "attempt_no": 1, "attempted_at": "2026-12-01T00:00:00Z", "payment_mode": "COD", "cod_amount": 499,
                    "customer": {"name": name, "phone": phone, "preferred_language": language},
                    "address": {"line1": "1, Old Road", "city": "Mumbai", "pincode": "400013"},
                    "items": [{"sku": "S", "name": "Kurta", "qty": 1}]},
            "awb": awb, "status": "NDR", "next_attempt": None, "payment_mode": "COD", "opted_out": False,
            "address": {"line1": "1, Old Road", "city": "Mumbai", "pincode": "400013"}, "timeline": []}
        return self.shipments[awb]["ndr"]

    def writes(self, awb):
        return [e[0] for e in self.shipments[awb]["timeline"]]

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.calls.append((request.method, request.url.path, request.headers.get("Idempotency-Key")))
        fault = self.faults.pop(0) if self.faults else None
        if self.down or fault == "500":
            return httpx.Response(500, json={"error": {"code": "INTERNAL"}})
        if fault == "429":
            return httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"code": "RATE_LIMITED"}})
        if fault == "timeout":
            raise httpx.ReadTimeout("slow")
        answer = self.answer(request)
        if fault == "lost":
            raise httpx.ReadTimeout("saved, but the reply is lost")
        return answer

    def answer(self, request):
        path = request.url.path.strip("/").split("/")
        if path[1] == "ndr":
            page, size = int(request.url.params.get("page", 1)), 50
            awb = request.url.params.get("awb")
            found = [{**s["ndr"], "status": "open"} for a, s in self.shipments.items() if awb in (None, a)]
            part = found[(page - 1) * size:page * size]
            return httpx.Response(200, json={"data": part, "page": page, "per_page": size, "total": len(found),
                                             "next_page": page + 1 if page * size < len(found) else None})
        if path[1] == "pincodes":
            ok = len(path[2]) == 6
            return httpx.Response(200, json={"pincode": path[2], "valid": ok, "serviceable": ok and path[2] not in UNSERVED})
        s = self.shipments[path[2]]
        view = lambda: {k: v for k, v in s.items() if k != "ndr"}
        if request.method == "GET":
            return httpx.Response(200, json=view())
        key = request.headers.get("Idempotency-Key")
        if key and key in self.seen:
            return httpx.Response(200, json=self.seen[key])
        body, action = json.loads(request.content or b"{}"), path[3]
        refuse = lambda status, code: httpx.Response(status, json={"error": {"code": code}})
        if s["opted_out"] and action != "opt-out":
            return refuse(409, "OPTED_OUT")
        if action == "reattempt":
            if date.fromisoformat(body["date"]).weekday() == 6:
                return refuse(422, "SUNDAY")
            s["status"], s["next_attempt"] = "REATTEMPT_SCHEDULED", {"date": body["date"], "slot": body["slot"]}
        elif action == "address":
            if body["pincode"] in UNSERVED:
                return refuse(422, "NOT_SERVICEABLE")
            s["address"] = body
        elif action == "payment-mode":
            s["payment_mode"] = "PREPAID_PENDING"
        elif action == "rto":
            s["status"] = "RTO_CONFIRMED"
        elif action == "opt-out":
            s["opted_out"] = True
        s["timeline"].append((action, body))
        if key:
            self.seen[key] = view()
        return httpx.Response(200, json=view())
