import asyncio
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from livekit import api, rtc

from src.handlers.call_helpers.telephony import livekit_dispatcher
from src.handlers.call_helpers.telephony.livekit_dispatcher import (
    DRAIN_POLL_SECONDS,
    BridgeDispatcher,
    _to_ws,
    build_app,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import (
    PLATFORM_DISPATCH_RULE_NAME,
    PLATFORM_INBOUND_TRUNK_NAME,
    SIP_ROOM_PREFIX,
    LiveKitSipTrunkManager,
    is_call_room,
    outbound_room_name,
)
from src.handlers.drain_token import DRAIN_TOKEN_HEADER, issue_drain_token
from src.services.numbers import SipRouteChangedError


def _drain_headers(client) -> dict[str, str]:
    return {DRAIN_TOKEN_HEADER: client._transport.app.state.drain_token}


async def _never(*_a) -> None:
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
    assert d.start_bridge("rm") is False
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
    assert d.active == 0


async def test_supervise_swallows_bridge_crash():
    async def boom(*_a) -> None:
        raise RuntimeError("connect failed")

    d = _dispatcher(spawn=boom)
    d.start_bridge("rm")
    await asyncio.sleep(0.05)
    assert d.active == 0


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
    assert not is_call_room(str(uuid4()))
    assert not is_call_room("e2e-idle")
    assert not is_call_room("")


async def test_route_ignores_empty_room_and_other_events():
    d = _dispatcher()
    noroom = api.WebhookEvent(event="room_started")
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
    assert disp.calls == [(b'{"event":"room_started"}', "Bearer sig")]


async def test_webhook_route_401_on_bad_signature():
    disp = _FakeDisp(raises=True)
    resp = await _post(disp, b"garbage", {"Authorization": "nope"})
    assert resp.status_code == 401


async def test_webhook_route_defaults_missing_auth_to_empty():
    disp = _FakeDisp()
    resp = await _post(disp, b"{}", {})
    assert resp.status_code == 200
    assert disp.calls[0][1] == ""


async def test_route_reports_disposition_for_aborted_outbound_callee(monkeypatch):
    d = _dispatcher()
    call_id = uuid4()
    ev = api.WebhookEvent(event="participant_connection_aborted")
    ev.room.name = outbound_room_name(call_id)
    ev.participant.kind = api.ParticipantInfo.SIP
    ev.participant.identity = "caller-+79991234567"
    ev.participant.disconnect_reason = rtc.DisconnectReason.USER_UNAVAILABLE
    mock = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_dispatcher.report_disposition", mock)
    await d._route(ev)
    mock.assert_awaited_once_with(str(call_id), rtc.DisconnectReason.USER_UNAVAILABLE)


async def test_route_ignores_aborted_for_non_callee(monkeypatch):
    d = _dispatcher()
    ev = api.WebhookEvent(event="participant_connection_aborted")
    ev.room.name = "rm"
    ev.participant.identity = "alloya-bot"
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
        draining = asyncio.create_task(client.get("/health/drain", headers=_drain_headers(client)))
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
        draining = asyncio.create_task(client.get("/health/drain", headers=_drain_headers(client)))
        await asyncio.sleep(DRAIN_POLL_SECONDS * 1.5)
        assert not draining.done()

        dispatcher.stop_bridge("room-live")
        response = await asyncio.wait_for(draining, timeout=5)

    assert response.json() == {"status": "drained", "active_bridges": 0}


async def test_drain_needs_the_token_only_the_pod_itself_can_read():
    dispatcher = _dispatcher()
    transport = httpx2.ASGITransport(app=build_app(dispatcher))

    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        bare = await client.get("/health/drain")
        wrong = await client.get(
            "/health/drain",
            headers={DRAIN_TOKEN_HEADER: _drain_headers(client)[DRAIN_TOKEN_HEADER] + "x"},
        )

    assert (bare.status_code, wrong.status_code) == (404, 404)
    assert dispatcher.accepting is True


def test_the_issued_token_is_readable_only_by_the_pod_user(tmp_path):
    path = tmp_path / "drain-token"

    token = issue_drain_token(path)

    assert path.read_text() == token
    assert len(token) >= 32
    assert oct(path.stat().st_mode & 0o777) == "0o600"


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
            await asyncio.sleep(0)
            cleaned.append("closed")

    d = _dispatcher(spawn=wedged)
    d.start_bridge(f"{SIP_ROOM_PREFIX}_+70000000002_wedged")
    await asyncio.sleep(0)

    forced = await d.stop_all_bridges()

    assert forced == 1
    assert cleaned == ["closed"]
    assert d.active == 0


class _SipApi:
    def __init__(self, trunks, rules):
        self.trunks = trunks
        self.rules = rules
        self.created = []
        self.updated = []

    async def list_inbound_trunk(self, request):
        return SimpleNamespace(items=self.trunks)

    async def list_dispatch_rule(self, request):
        return SimpleNamespace(items=self.rules)

    async def create_dispatch_rule(self, request):
        self.created.append(request)
        return SimpleNamespace(sip_dispatch_rule_id="rule-new")

    async def update_dispatch_rule(self, rule_id, replacement):
        self.updated.append((rule_id, replacement))


def _lk(sip):
    lk = SimpleNamespace(sip=sip)

    async def aclose():
        pass

    lk.aclose = aclose
    return lk


def _rule(trunk_id, prefix, rule_id="rule-1"):
    return api.SIPDispatchRuleInfo(
        sip_dispatch_rule_id=rule_id,
        inbound_numbers=["+70000000001"],
        hide_phone_number=True,
        name=PLATFORM_DISPATCH_RULE_NAME,
        attributes={"alloya.platformTrunk": trunk_id, "other": "kept"},
        trunk_ids=[trunk_id],
        rule=api.SIPDispatchRule(
            dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=prefix, pin="1234")
        ),
    )


async def test_the_platform_rule_is_created_when_the_trunk_exists_and_no_rule_does(monkeypatch):
    sip = _SipApi([SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="trunk-9")], [])
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(sip))

    assert await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule() == "rule-new"

    assert [r.trunk_ids for r in sip.created] == [["trunk-9"]]
    assert sip.created[0].rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX


async def test_a_rule_pinned_to_a_stale_trunk_or_prefix_is_updated_in_place(monkeypatch):
    sip = _SipApi(
        [SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="trunk-9")],
        [_rule("trunk-old", "call")],
    )
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(sip))

    assert await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule() == "rule-1"

    assert sip.created == []
    ((rule_id, replacement),) = sip.updated
    assert rule_id == "rule-1"
    assert replacement.hide_phone_number and list(replacement.inbound_numbers) == ["+70000000001"]
    assert replacement.rule.dispatch_rule_individual.pin == "1234"
    assert dict(replacement.attributes) == {"alloya.platformTrunk": "trunk-9", "other": "kept"}
    assert list(replacement.trunk_ids) == ["trunk-9"]
    assert replacement.rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX


@pytest.mark.parametrize("duplicate", ["trunk", "rule"])
async def test_ambiguous_platform_inventory_preserves_all_bindings(monkeypatch, duplicate):
    trunks = [SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="ST_platform")]
    rules = [_rule("ST_old", "old")]
    if duplicate == "trunk":
        trunks.append(SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="ST_other"))
    else:
        rules.append(_rule("ST_other", SIP_ROOM_PREFIX, rule_id="SDR_other"))
    sip = _SipApi(trunks, rules)
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(sip))
    with pytest.raises(SipRouteChangedError):
        await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule()
    assert not sip.created and not sip.updated


@pytest.mark.parametrize("custom", ["shared", "direct"])
async def test_reconciliation_preserves_a_custom_dispatch_rule(monkeypatch, custom):
    rule = _rule("trunk-old", "call")
    if custom == "shared":
        rule.trunk_ids.append("other")
    else:
        rule.rule.dispatch_rule_direct.CopyFrom(api.SIPDispatchRuleDirect(room_name="custom", pin="1234"))
    sip = _SipApi([SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="trunk-9")], [rule])
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(sip))
    before = rule.SerializeToString()
    with pytest.raises(SipRouteChangedError):
        await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule()
    assert not sip.created and not sip.updated
    assert rule.SerializeToString() == before


async def test_a_matching_rule_is_left_alone_and_no_trunk_means_no_rule(monkeypatch):
    matching = _SipApi(
        [SimpleNamespace(name=PLATFORM_INBOUND_TRUNK_NAME, sip_trunk_id="trunk-9")], [_rule("trunk-9", SIP_ROOM_PREFIX)]
    )
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(matching))
    assert await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule() == "rule-1"
    assert (matching.created, matching.updated) == ([], [])

    absent = _SipApi([SimpleNamespace(name="e2e-loopback", sip_trunk_id="trunk-1")], [])
    monkeypatch.setattr(LiveKitSipTrunkManager, "_api", lambda self: _lk(absent))
    assert await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule() is None
    assert (absent.created, absent.updated) == ([], [])


async def test_a_failed_reconciliation_keeps_retrying_instead_of_serving_a_stale_rule(monkeypatch):
    attempts = []

    async def flaky(self):
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise RuntimeError("livekit unreachable")
        return "rule-1"

    monkeypatch.setattr(LiveKitSipTrunkManager, "reconcile_platform_dispatch_rule", flaky)
    monkeypatch.setattr(livekit_dispatcher, "DISPATCH_RULE_RETRY_SECONDS", 0)

    await livekit_dispatcher.keep_dispatch_rule_reconciled()

    assert len(attempts) == 3
