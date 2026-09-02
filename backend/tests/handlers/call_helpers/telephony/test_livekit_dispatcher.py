import asyncio
import types
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from livekit import api, rtc

from src.handlers.call_helpers.telephony.livekit_dispatcher import (
    DRAIN_POLL_SECONDS,
    BridgeDispatcher,
    _to_ws,
    build_app,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import SIP_ROOM_PREFIX, is_call_room, outbound_room_name


async def _never(*_a) -> None:  # a bridge that stays up (live call)
    await asyncio.Event().wait()


def _dispatcher(spawn=_never) -> BridgeDispatcher:
    return BridgeDispatcher(url="http://lk:7880", key="k", secret="s", spawn=spawn)


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://lk:7880", "wss://lk:7880"), ("http://lk:7880", "ws://lk:7880"), ("ws://lk:7880", "ws://lk:7880")],
)
def test_to_ws_scheme_swap(url, expected):
    assert _to_ws(url) == expected


async def test_start_bridge_spawns_once_and_dedups():
    d = _dispatcher()
    assert d.start_bridge("rm") is True
    assert d.start_bridge("rm") is False  # webhook redelivery -> no second bridge
    await asyncio.sleep(0)
    assert d.active == 1
    d.stop_bridge("rm")
    await asyncio.sleep(0)
    assert d.active == 0


async def test_supervise_removes_from_registry_when_bridge_returns():
    async def quick(*_a) -> None:
        return

    d = _dispatcher(spawn=quick)
    d.start_bridge("rm")
    await asyncio.sleep(0.05)
    assert d.active == 0  # task self-removed when run_bridge returned (caller hung up)


async def test_supervise_swallows_bridge_crash():
    async def boom(*_a) -> None:
        raise RuntimeError("connect failed")

    d = _dispatcher(spawn=boom)
    d.start_bridge("rm")
    await asyncio.sleep(0.05)
    assert d.active == 0  # crash logged, registry cleaned, dispatcher still healthy


async def test_route_starts_on_room_started_and_stops_on_finished():
    d = _dispatcher()
    started = api.WebhookEvent(event="room_started")
    started.room.name = f"{SIP_ROOM_PREFIX}_+70000000002_abc"
    await d._route(started)
    assert d.active == 1

    finished = api.WebhookEvent(event="room_finished")
    finished.room.name = f"{SIP_ROOM_PREFIX}_+70000000002_abc"
    await d._route(finished)
    await asyncio.sleep(0)
    assert d.active == 0


async def test_route_never_bridges_a_room_neither_leg_would_have_created():
    d = _dispatcher()
    for name in ("e2e-idle", "monitor-42", "callback", "call"):
        started = api.WebhookEvent(event="room_started")
        started.room.name = name
        await d._route(started)

    assert d.active == 0


def test_the_filter_matches_the_rooms_the_dispatch_rule_actually_creates():
    rule = api.SIPDispatchRuleIndividual(room_prefix=SIP_ROOM_PREFIX)

    assert is_call_room(f"{rule.room_prefix}_+79001234567_x7Ya")
    assert not is_call_room(f"{rule.room_prefix}back_room")


def test_the_filter_matches_the_room_an_outbound_call_actually_creates():
    assert is_call_room(outbound_room_name(uuid4()))
    assert not is_call_room(str(uuid4()))  # UUID shape is not ownership on a shared LiveKit server
    assert not is_call_room("e2e-idle")
    assert not is_call_room("")


async def test_route_ignores_empty_room_and_other_events():
    d = _dispatcher()
    noroom = api.WebhookEvent(event="room_started")  # room.name == ""
    await d._route(noroom)
    other = api.WebhookEvent(event="track_published")
    other.room.name = "rm"
    await d._route(other)
    assert d.active == 0


async def test_handle_webhook_verifies_then_routes(monkeypatch):
    d = _dispatcher()
    event = api.WebhookEvent(event="room_started")
    event.room.name = f"{SIP_ROOM_PREFIX}_+70000000002_abc"
    monkeypatch.setattr(d, "_verifier", lambda: types.SimpleNamespace(receive=lambda body, auth: event))

    assert await d.handle_webhook(b"{}", "Bearer tok") == "room_started"
    assert d.active == 1
    d.stop_bridge(f"{SIP_ROOM_PREFIX}_+70000000002_abc")


async def test_handle_webhook_propagates_bad_signature(monkeypatch):
    def explode(body, auth):
        raise ValueError("bad signature")

    d = _dispatcher()
    monkeypatch.setattr(d, "_verifier", lambda: types.SimpleNamespace(receive=explode))
    with pytest.raises(ValueError):
        await d.handle_webhook(b"{}", "bad")
    assert d.active == 0


class _FakeDisp:
    accepting = True
    active = 0

    def __init__(self, raises: bool = False) -> None:
        self.calls: list[tuple[bytes, str]] = []
        self._raises = raises

    async def handle_webhook(self, body: bytes, auth_token: str) -> str:
        self.calls.append((body, auth_token))
        if self._raises:
            raise ValueError("bad signature")
        return "room_started"


async def _post(disp: _FakeDisp, body: bytes, headers: dict[str, str]) -> httpx2.Response:
    transport = httpx2.ASGITransport(app=build_app(disp))
    async with httpx2.AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.post("/livekit/webhook", content=body, headers=headers)


async def test_webhook_route_200_and_forwards_body_and_auth():
    disp = _FakeDisp()
    resp = await _post(disp, b'{"event":"room_started"}', {"Authorization": "Bearer sig"})
    assert resp.status_code == 200
    assert disp.calls == [(b'{"event":"room_started"}', "Bearer sig")]  # raw body + auth header passed through


async def test_webhook_route_401_on_bad_signature():
    disp = _FakeDisp(raises=True)
    resp = await _post(disp, b"garbage", {"Authorization": "nope"})
    assert resp.status_code == 401  # verifier raised -> rejected, not a 500


async def test_webhook_route_defaults_missing_auth_to_empty():
    disp = _FakeDisp()
    resp = await _post(disp, b"{}", {})  # no Authorization header
    assert resp.status_code == 200
    assert disp.calls[0][1] == ""  # request.headers.get("Authorization", "")


async def test_route_reports_disposition_for_aborted_outbound_callee(monkeypatch):
    d = _dispatcher()
    ev = api.WebhookEvent(event="participant_connection_aborted")  # the real event for an unanswered callee
    ev.room.name = "11111111-1111-1111-1111-111111111111"
    ev.participant.identity = "caller-+79991234567"
    ev.participant.disconnect_reason = rtc.DisconnectReason.USER_UNAVAILABLE
    mock = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_dispatcher.report_disposition", mock)
    await d._route(ev)
    mock.assert_awaited_once_with("11111111-1111-1111-1111-111111111111", rtc.DisconnectReason.USER_UNAVAILABLE)


async def test_route_ignores_aborted_for_non_callee(monkeypatch):
    d = _dispatcher()
    ev = api.WebhookEvent(event="participant_connection_aborted")
    ev.room.name = "rm"
    ev.participant.identity = "alloya-bot"  # our own bridge bot, not an originated callee
    mock = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_dispatcher.report_disposition", mock)
    await d._route(ev)
    mock.assert_not_awaited()


async def test_route_ignores_participant_left(monkeypatch):
    d = _dispatcher()
    ev = api.WebhookEvent(event="participant_left")
    ev.room.name = "rm"
    ev.participant.identity = "caller-+79991234567"
    ev.participant.disconnect_reason = rtc.DisconnectReason.USER_REJECTED
    mock = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_dispatcher.report_disposition", mock)
    await d._route(ev)
    mock.assert_not_awaited()


async def test_draining_refuses_new_bridges_so_the_pod_can_finish_its_calls():
    dispatcher = _dispatcher()
    assert dispatcher.start_bridge("room-before") is True
    transport = httpx2.ASGITransport(app=build_app(dispatcher))

    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        draining = asyncio.create_task(client.get("/health/drain"))
        await asyncio.sleep(DRAIN_POLL_SECONDS * 1.5)

        assert dispatcher.start_bridge("room-after") is False
        assert dispatcher.active == 1

        dispatcher.stop_bridge("room-before")
        await asyncio.wait_for(draining, timeout=5)


async def test_drain_endpoint_blocks_while_a_call_is_still_bridged():
    dispatcher = _dispatcher()
    dispatcher.start_bridge("room-live")
    app = build_app(dispatcher)
    transport = httpx2.ASGITransport(app=app)

    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        draining = asyncio.create_task(client.get("/health/drain"))
        await asyncio.sleep(DRAIN_POLL_SECONDS * 1.5)
        assert not draining.done()

        dispatcher.stop_bridge("room-live")
        response = await asyncio.wait_for(draining, timeout=5)

    assert response.json() == {"status": "drained", "active_bridges": 0}


async def test_drain_endpoint_is_not_reachable_from_outside_the_pod():
    dispatcher = _dispatcher()
    transport = httpx2.ASGITransport(app=build_app(dispatcher), client=("10.0.0.9", 5000))

    async with httpx2.AsyncClient(transport=transport, base_url="http://alloya") as client:
        response = await client.get("/health/drain")

    assert response.status_code == 404


async def test_a_draining_pod_reports_unready_so_kubernetes_stops_routing_to_it():
    dispatcher = _dispatcher()
    transport = httpx2.ASGITransport(app=build_app(dispatcher))

    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        assert (await client.get("/health")).status_code == 200

        dispatcher.stop_accepting()
        draining = await client.get("/health")

    assert draining.status_code == 503
    assert draining.json()["status"] == "draining"


async def test_a_draining_pod_makes_livekit_redeliver_instead_of_dropping_the_call():
    dispatcher = _dispatcher()
    dispatcher.stop_accepting()
    transport = httpx2.ASGITransport(app=build_app(dispatcher))

    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        refused = await client.post("/livekit/webhook", content=b"{}")

    assert refused.status_code == 503
    assert dispatcher.active == 0


async def test_force_stopping_a_wedged_bridge_lets_it_run_its_cleanup():
    cleaned: list[str] = []

    async def wedged(*_a) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)  # the real bridge awaits ws.close(4001) here
            cleaned.append("closed")

    d = _dispatcher(spawn=wedged)
    d.start_bridge(f"{SIP_ROOM_PREFIX}_+70000000002_wedged")
    await asyncio.sleep(0)

    forced = await d.stop_all_bridges()

    assert forced == 1
    assert cleaned == ["closed"]
    assert d.active == 0
