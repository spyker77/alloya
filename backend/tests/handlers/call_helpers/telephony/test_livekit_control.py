from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from livekit.api.twirp_client import TwirpError

from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient, OutboundTrunkError
from src.taskiq.tasks.call import _initiate_livekit_call

_API_URL = "src.handlers.call_helpers.telephony.livekit_control.CONFIG.LIVEKIT_API_URL"
_API_KEY = "src.handlers.call_helpers.telephony.livekit_control.CONFIG.LIVEKIT_API_KEY"
_API_SECRET = "src.handlers.call_helpers.telephony.livekit_control.CONFIG.LIVEKIT_API_SECRET"
_TRUNK_NAME = "src.handlers.call_helpers.telephony.livekit_control.CONFIG.LIVEKIT_SIP_OUTBOUND_TRUNK_NAME"


def _fake_lk() -> MagicMock:
    lk = MagicMock()
    lk.room.delete_room = AsyncMock()
    lk.sip.create_sip_participant = AsyncMock()
    lk.aclose = AsyncMock()
    return lk


def _trunk(name: str, trunk_id: str) -> MagicMock:
    t = MagicMock()
    t.name = name
    t.sip_trunk_id = trunk_id
    return t


def _with_server_creds(monkeypatch):
    monkeypatch.setattr(_API_URL, "https://lk.host:7880")
    monkeypatch.setattr(_API_KEY, "key")
    monkeypatch.setattr(_API_SECRET, "secret")


def _resolvable(monkeypatch, lk, trunk_id: str = "ST_outbound"):
    monkeypatch.setattr(_TRUNK_NAME, "exolve-outbound")
    lk.sip.list_sip_outbound_trunk = AsyncMock(return_value=MagicMock(items=[_trunk("exolve-outbound", trunk_id)]))


async def test_terminate_returns_false_without_credentials(monkeypatch):
    monkeypatch.setattr(_API_URL, "")
    assert await LiveKitControlClient().terminate_call("room-1") is False


async def test_terminate_deletes_room_and_closes(monkeypatch):
    _with_server_creds(monkeypatch)
    lk = _fake_lk()
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.terminate_call("room-42") is True
    lk.room.delete_room.assert_awaited_once()
    assert lk.room.delete_room.await_args.args[0].room == "room-42"
    lk.aclose.assert_awaited_once()


async def test_terminate_returns_false_and_closes_on_error(monkeypatch):
    _with_server_creds(monkeypatch)
    lk = _fake_lk()
    lk.room.delete_room = AsyncMock(side_effect=RuntimeError("boom"))
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.terminate_call("room-x") is False
    lk.aclose.assert_awaited_once()  # cleanup runs even when the call raises


async def test_terminate_treats_an_already_gone_room_as_terminated(monkeypatch):
    _with_server_creds(monkeypatch)
    lk = _fake_lk()
    lk.room.delete_room = AsyncMock(
        side_effect=TwirpError("not_found", "twirp error unknown: requested room does not exist", status=404)
    )
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.terminate_call("room-gone") is True
    lk.aclose.assert_awaited_once()


async def test_terminate_still_fails_on_a_non_not_found_twirp_error(monkeypatch):
    _with_server_creds(monkeypatch)
    lk = _fake_lk()
    lk.room.delete_room = AsyncMock(side_effect=TwirpError("internal", "boom", status=500))
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.terminate_call("room-y") is False
    lk.aclose.assert_awaited_once()


def _via_transfer(client: LiveKitControlClient, room: str, to: str):
    return client.transfer_call(room, to)


def _via_dial_outbound(client: LiveKitControlClient, room: str, to: str):
    return client.dial_outbound(room, to, "+74950001100", trunk_id=None)


_DIAL_METHODS = [pytest.param(_via_transfer, id="transfer"), pytest.param(_via_dial_outbound, id="dial_outbound")]


async def test_transfer_dials_human_into_room(monkeypatch):
    lk = _fake_lk()
    _resolvable(monkeypatch, lk)
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.transfer_call("room-7", "+74951234567") is True
    req = lk.sip.create_sip_participant.await_args.args[0]
    assert req.sip_trunk_id == "ST_outbound"
    assert req.sip_call_to == "+74951234567"
    assert req.room_name == "room-7"
    assert req.sip_number == ""  # transfer uses the trunk default caller-ID
    assert req.max_call_duration.seconds > 0  # cost cap on the outbound leg
    assert lk.aclose.await_count == 3  # occupancy check + resolve + create each open and close a client


async def test_dial_outbound_dials_callee_into_room(monkeypatch):
    lk = _fake_lk()
    _resolvable(monkeypatch, lk)
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.dial_outbound("call-id-room", "+74951234567", "+74950001100", trunk_id=None) is True
    req = lk.sip.create_sip_participant.await_args.args[0]
    assert req.sip_trunk_id == "ST_outbound"
    assert req.sip_call_to == "+74951234567"
    assert req.sip_number == "+74950001100"  # tenant DID as caller-ID
    assert req.room_name == "call-id-room"  # room == call id so terminate's delete_room matches
    assert req.max_call_duration.seconds > 0  # cost cap on the outbound leg
    assert lk.aclose.await_count == 2  # resolve + create each open and close a client


@pytest.mark.parametrize("dial", _DIAL_METHODS)
async def test_a_missing_trunk_stops_the_dial_on_both_paths(dial, monkeypatch):
    monkeypatch.setattr(_TRUNK_NAME, "")
    lk = _fake_lk()
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    if dial is _via_transfer:
        assert await dial(client, "room-1", "+74951234567") is False
    else:
        with pytest.raises(OutboundTrunkError, match="not configured"):
            await dial(client, "room-1", "+74951234567")
    lk.sip.create_sip_participant.assert_not_awaited()


@pytest.mark.parametrize("bad_number", ["+12025550100", "+7803123456"])  # foreign + RU premium range
@pytest.mark.parametrize("dial", _DIAL_METHODS)
async def test_dial_refuses_disallowed_destination(monkeypatch, dial, bad_number):
    lk = _fake_lk()  # destination check short-circuits before any trunk resolution
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await dial(client, "room-7", bad_number) is False
    lk.sip.create_sip_participant.assert_not_awaited()


@pytest.mark.parametrize("dial", _DIAL_METHODS)
async def test_dial_returns_false_on_error(monkeypatch, dial):
    lk = _fake_lk()
    _resolvable(monkeypatch, lk)
    lk.sip.create_sip_participant = AsyncMock(side_effect=RuntimeError("boom"))
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await dial(client, "room-7", "+74951234567") is False
    assert lk.aclose.await_count == (3 if dial is _via_transfer else 2)


async def test_initiate_livekit_call_returns_room_named_by_call_id(monkeypatch):
    job_id = uuid4()
    monkeypatch.setattr(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True))
    assert await _initiate_livekit_call(job_id, "+74951234567", "+74950000000", None) == str(job_id)


async def test_initiate_livekit_call_raises_when_origination_fails(monkeypatch):
    monkeypatch.setattr(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=False))
    with pytest.raises(RuntimeError):
        await _initiate_livekit_call(uuid4(), "+74951234567", "+74950000000", None)


async def test_dial_outbound_resolves_trunk_by_name(monkeypatch):
    monkeypatch.setattr(_TRUNK_NAME, "exolve-outbound")
    lk = _fake_lk()
    lk.sip.list_sip_outbound_trunk = AsyncMock(
        return_value=MagicMock(items=[_trunk("other", "ST_x"), _trunk("exolve-outbound", "ST_resolved")])
    )
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.dial_outbound("room-1", "+74951234567", "+74950001100", trunk_id=None) is True
    assert lk.sip.create_sip_participant.await_args.args[0].sip_trunk_id == "ST_resolved"


async def test_dial_outbound_resolves_per_dial(monkeypatch):
    monkeypatch.setattr(_TRUNK_NAME, "exolve-outbound")
    lk = _fake_lk()
    lk.sip.list_sip_outbound_trunk = AsyncMock(return_value=MagicMock(items=[_trunk("exolve-outbound", "ST_resolved")]))
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    await client.dial_outbound("room-1", "+74951234567", "+74950001100", trunk_id=None)
    await client.dial_outbound("room-2", "+74951234567", "+74950001100", trunk_id=None)
    assert lk.sip.list_sip_outbound_trunk.await_count == 2  # resolved by name each dial — no cache to go stale


async def test_dial_outbound_no_trunk_matching_name(monkeypatch):
    monkeypatch.setattr(_TRUNK_NAME, "exolve-outbound")
    lk = _fake_lk()
    lk.sip.list_sip_outbound_trunk = AsyncMock(return_value=MagicMock(items=[_trunk("other", "ST_x")]))
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    with pytest.raises(OutboundTrunkError, match="no trunk named"):
        await client.dial_outbound("room-1", "+74951234567", "+74950001100", trunk_id=None)
    lk.sip.create_sip_participant.assert_not_awaited()


async def test_dial_outbound_with_explicit_trunk_skips_resolution(monkeypatch):
    lk = _fake_lk()
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.dial_outbound("room-9", "+74951234567", "+74950001100", trunk_id="OT_byoc") is True
    lk.sip.list_sip_outbound_trunk.assert_not_called()
    req = lk.sip.create_sip_participant.await_args.args[0]
    assert req.sip_trunk_id == "OT_byoc"
    assert req.sip_number == "+74950001100"


async def test_transfer_always_uses_shared_trunk(monkeypatch):
    lk = _fake_lk()
    _resolvable(monkeypatch, lk)
    client = LiveKitControlClient()
    monkeypatch.setattr(client, "_api", lambda: lk)

    assert await client.transfer_call("room-10", "+74951234567") is True
    lk.sip.list_sip_outbound_trunk.assert_awaited_once()  # resolved by name, never per-phone
    assert lk.sip.create_sip_participant.await_args.args[0].sip_trunk_id == "ST_outbound"
