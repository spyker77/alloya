import time
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx2
import orjson
import pytest
from livekit import api, rtc

from src.enums.common import CurrencyEnum
from src.enums.telephony import CallOutcomeEnum, CallStatusEnum, EndCallReasonEnum
from src.handlers.call_helpers.telephony.livekit_bridge import run_bridge
from src.handlers.call_helpers.telephony.livekit_dispatcher import BridgeDispatcher
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.handlers.call_helpers.telephony.livekit_webhook import disconnect_reason_to_end_reason
from src.services.call import CallService
from src.utils.webhook_signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, compute_signature


def _livekit_signed(secret: str, body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    return {
        SIGNATURE_HEADER: compute_signature(secret, ts, body),
        TIMESTAMP_HEADER: ts,
        "Content-Type": "application/json",
    }


@pytest.mark.parametrize(
    "reason, expected",
    [
        (rtc.DisconnectReason.USER_UNAVAILABLE, EndCallReasonEnum.DIAL_UNAVAILABLE),
        (rtc.DisconnectReason.CONNECTION_TIMEOUT, EndCallReasonEnum.NO_ANSWER),
        (rtc.DisconnectReason.USER_REJECTED, EndCallReasonEnum.DIAL_REJECTED),
        (rtc.DisconnectReason.SIP_TRUNK_FAILURE, EndCallReasonEnum.SIP_TRUNK_FAILURE),
        (rtc.DisconnectReason.CLIENT_INITIATED, None),
        (rtc.DisconnectReason.UNKNOWN_REASON, None),
        (None, None),
        (999, None),
    ],
)
def test_disconnect_reason_to_end_reason(reason, expected):
    assert disconnect_reason_to_end_reason(reason) == expected


async def test_disposition_endpoint_finalizes_no_answer(test_client, monkeypatch):
    secret = "lk-secret"
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    call_id = uuid4()
    body = orjson.dumps({"call_id": str(call_id), "disconnect_reason": int(rtc.DisconnectReason.USER_UNAVAILABLE)})
    with patch("src.api.webhook.CallService.finalize_unanswered_outbound", new=AsyncMock()) as mock_fin:
        resp = await test_client.post("/webhook/call/disposition", content=body, headers=_livekit_signed(secret, body))
    assert resp.status_code == 200
    mock_fin.assert_awaited_once()
    assert mock_fin.await_args.args[1] == call_id
    assert mock_fin.await_args.args[2] == EndCallReasonEnum.DIAL_UNAVAILABLE


async def test_disposition_endpoint_skips_answered(test_client, monkeypatch):
    secret = "lk-secret"
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    body = orjson.dumps({"call_id": str(uuid4()), "disconnect_reason": int(rtc.DisconnectReason.CLIENT_INITIATED)})
    with patch("src.api.webhook.CallService.finalize_unanswered_outbound", new=AsyncMock()) as mock_fin:
        resp = await test_client.post("/webhook/call/disposition", content=body, headers=_livekit_signed(secret, body))
    assert resp.status_code == 200
    mock_fin.assert_not_awaited()


async def test_disposition_endpoint_rejects_bad_signature(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET", "lk-secret"
    )
    body = orjson.dumps({"call_id": str(uuid4()), "disconnect_reason": int(rtc.DisconnectReason.USER_UNAVAILABLE)})
    headers = {
        SIGNATURE_HEADER: "deadbeef",
        TIMESTAMP_HEADER: str(int(time.time())),
        "Content-Type": "application/json",
    }
    with patch("src.api.webhook.CallService.finalize_unanswered_outbound", new=AsyncMock()) as mock_fin:
        resp = await test_client.post("/webhook/call/disposition", content=body, headers=headers)
    assert resp.status_code == 401
    mock_fin.assert_not_awaited()


async def test_disposition_pipeline_end_to_end(test_client, db_session, test_user, test_assistant, monkeypatch):
    secret = "lk-webhook-secret"
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_bridge.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    monkeypatch.setattr("src.services.call.can_workspace_make_calls", AsyncMock(return_value=(True, "")))

    call = CallService.build_outbound_call(
        called_number="+79991234567",
        outgoing_number="+74951234567",
        assistant_id=test_assistant.id,
        team_id=None,
        assistant_config={},
        workspace_id=test_user.workspace_id,
        currency=CurrencyEnum.RUB,
    )
    call.status = CallStatusEnum.PROCESSING
    db_session.add(call)
    await db_session.commit()

    captured: dict = {}

    def _capture(request: httpx2.Request) -> httpx2.Response:
        captured["content"] = request.content
        captured["headers"] = dict(request.headers)
        return httpx2.Response(200)

    transport = httpx2.MockTransport(_capture)
    real_client = httpx2.AsyncClient
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.livekit_bridge.httpx2.AsyncClient",
        lambda **_kw: real_client(transport=transport),
    )

    ev = api.WebhookEvent(event="participant_connection_aborted")
    ev.room.name = outbound_room_name(call.id)
    ev.participant.kind = api.ParticipantInfo.SIP
    ev.participant.identity = "caller-+79991234567"
    ev.participant.disconnect_reason = rtc.DisconnectReason.USER_UNAVAILABLE

    await BridgeDispatcher(url="http://lk:7880", key="k", secret=secret, spawn=run_bridge)._route(ev)
    assert "content" in captured

    sig_headers = {
        k: v
        for k, v in captured["headers"].items()
        if k.lower() in ("x-alloya-signature", "x-alloya-timestamp", "content-type")
    }
    resp = await test_client.post("/webhook/call/disposition", content=captured["content"], headers=sig_headers)
    assert resp.status_code == 200

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.end_call_reason == EndCallReasonEnum.DIAL_UNAVAILABLE
    assert call.outcome == CallOutcomeEnum.NO_CONNECTION


async def test_the_endpoint_accepts_the_room_name_an_outbound_call_is_actually_given(test_client, monkeypatch):
    secret = "lk-webhook-secret"
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    call_id = uuid4()
    body = orjson.dumps(
        {
            "call_id": outbound_room_name(call_id),
            "disconnect_reason": int(rtc.DisconnectReason.USER_UNAVAILABLE),
        }
    )

    with patch.object(CallService, "finalize_unanswered_outbound", AsyncMock(return_value=True)) as mock_fin:
        resp = await test_client.post("/webhook/call/disposition", content=body, headers=_livekit_signed(secret, body))

    assert resp.status_code == 200
    assert mock_fin.await_args.args[1] == call_id
