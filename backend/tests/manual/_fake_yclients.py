import asyncio
from collections import Counter
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

FAKE_PORT = 8077
COMPANY_ID = 777
SERVICES = [
    {"id": 101, "title": "Женская стрижка", "price_min": 2500, "seance_length": 3600},
    {"id": 102, "title": "Маникюр", "price_min": 1800, "seance_length": 5400},
    {"id": 103, "title": "Сложное окрашивание", "price_min": 7000, "seance_length": 10800},
]
SLOT_TAKEN_CODE = 433
SLOW_MODE_DELAY_S = 4.0


class FakeState:
    def __init__(self) -> None:
        self.mode = "ok"
        self.slots: dict[str, list[str]] = {}
        self.bookings: list[dict[str, Any]] = []
        self.hits: Counter = Counter()
        self.next_record_id = 9000

    def reset(self) -> None:
        self.__init__()


STATE = FakeState()


def _ok(data: Any) -> JSONResponse:
    return JSONResponse({"success": True, "data": data})


def _business_error(code: int, message: str) -> JSONResponse:
    return JSONResponse({"success": False, "meta": {"code": code, "message": message}}, status_code=422)


def slot_key(service_id: int, date: str) -> str:
    return f"{service_id}:{date}"


def build_app() -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def gate(request: Request, call_next):
        if request.url.path.startswith("/_fake/"):
            return await call_next(request)
        STATE.hits[request.url.path.split("/")[3] if request.url.path.startswith("/api/") else "other"] += 1
        if STATE.mode == "down":
            return JSONResponse({"error": "internal"}, status_code=500)
        if STATE.mode == "slow":
            await asyncio.sleep(SLOW_MODE_DELAY_S)
        return await call_next(request)

    @app.get("/api/v1/book_services/{cid}")
    async def book_services(cid: int):
        return _ok({"services": SERVICES, "categories": []})

    @app.get("/api/v1/book_times/{cid}/{staff_id}/{date}")
    async def book_times(cid: int, staff_id: int, date: str, request: Request):
        service_ids = [int(v) for k, v in request.query_params.multi_items() if k == "service_ids[]"]
        times = [
            {"time": hhmm, "datetime": f"{date}T{hhmm}:00"}
            for sid in service_ids or [s["id"] for s in SERVICES]
            for hhmm in STATE.slots.get(slot_key(sid, date), [])
        ]
        return _ok(times)

    @app.post("/api/v1/book_record/{cid}")
    async def book_record(cid: int, request: Request):
        body = await request.json()
        if STATE.mode == "race":
            return _business_error(SLOT_TAKEN_CODE, "Время уже занято")
        appointment = (body.get("appointments") or [{}])[0]
        when = str(appointment.get("datetime") or "")
        date, _, hhmm_full = when.partition("T")
        hhmm = hhmm_full[:5]
        booked_services = [int(s) for s in appointment.get("services") or []]
        held = any(hhmm in STATE.slots.get(slot_key(sid, date), []) for sid in booked_services)
        if not held:
            return _business_error(SLOT_TAKEN_CODE, "Время уже занято")
        for sid in booked_services:
            key = slot_key(sid, date)
            if hhmm in STATE.slots.get(key, []):
                STATE.slots[key].remove(hhmm)
        STATE.next_record_id += 1
        record = {
            "id": STATE.next_record_id,
            "datetime": when,
            "services": booked_services,
            "fullname": body.get("fullname"),
            "phone": body.get("phone"),
        }
        STATE.bookings.append(record)
        return _ok([record])

    @app.get("/api/v1/clients/{cid}")
    async def clients(cid: int, request: Request):
        digits = str(request.query_params.get("phone") or "").lstrip("+")
        matched = [
            {"id": 55, "phone": b["phone"], "name": b["fullname"]}
            for b in STATE.bookings
            if str(b.get("phone") or "").lstrip("+")[-10:] == digits[-10:]
        ]
        return _ok(matched[:1])

    @app.get("/api/v1/records/{cid}")
    async def records(cid: int):
        return _ok(STATE.bookings)

    @app.put("/api/v1/book_record/{cid}/{record_id}")
    async def reschedule(cid: int, record_id: int, request: Request):
        body = await request.json()
        for b in STATE.bookings:
            if b["id"] == record_id:
                b["datetime"] = body.get("datetime")
                return _ok(b)
        return JSONResponse({"error": "not found"}, status_code=404)

    @app.delete("/api/v1/record/{cid}/{record_id}")
    async def cancel(cid: int, record_id: int):
        STATE.bookings = [b for b in STATE.bookings if b["id"] != record_id]
        return JSONResponse(None, status_code=204)

    @app.post("/_fake/reset")
    async def fake_reset():
        STATE.reset()
        return {"ok": True}

    @app.post("/_fake/mode")
    async def fake_mode(request: Request):
        STATE.mode = (await request.json())["mode"]
        return {"ok": True, "mode": STATE.mode}

    @app.post("/_fake/seed_slots")
    async def fake_seed(request: Request):
        body = await request.json()
        STATE.slots[slot_key(int(body["service_id"]), body["date"])] = list(body["times"])
        return {"ok": True}

    @app.get("/_fake/state")
    async def fake_state():
        return {
            "mode": STATE.mode,
            "slots": STATE.slots,
            "bookings": STATE.bookings,
            "hits": dict(STATE.hits),
        }

    return app


async def serve_fake() -> uvicorn.Server:
    server = uvicorn.Server(
        uvicorn.Config(
            build_app(),
            host="0.0.0.0",
            port=FAKE_PORT,
            log_level="warning",
            lifespan="off",
        )
    )
    asyncio.get_running_loop().create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    return server
