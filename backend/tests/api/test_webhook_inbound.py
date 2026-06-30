import asyncio
import hashlib
import hmac
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import orjson

from src.api.webhook import handle_media_stream
from src.security.jwt import create_stream_token


def _voximplant_signature(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def test_voximplant_inbound_unsigned_returns_401_when_secret_configured(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "vox-secret",
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        json={
            "caller": "+79991234567",
            "called": "+74951234567",
            "session_id": "vox-sess-1",
        },
    )

    assert response.status_code == 401


async def test_voximplant_inbound_wrong_signature_returns_401(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "vox-secret",
    )
    body = orjson.dumps(
        {
            "caller": "+79991234567",
            "called": "+74951234567",
            "session_id": "vox-sess-2",
        }
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Alloya-Signature": "deadbeef" * 8,
        },
    )

    assert response.status_code == 401


async def test_voximplant_inbound_valid_signature_unknown_number_returns_problem_json(test_client, monkeypatch):
    secret = "vox-secret"
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        secret,
    )
    body = orjson.dumps(
        {
            "caller": "+79991234567",
            "called": "+79999999999",
            "session_id": "vox-sess-3",
        }
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Alloya-Signature": _voximplant_signature(secret, body),
        },
    )

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    payload = response.json()
    assert payload["status"] == 422
    assert payload["title"] == "Inbound call rejected"
    assert payload["error_code"] == "unknown_number"
    assert "type" in payload
    assert "detail" in payload


async def test_voximplant_inbound_malformed_body_returns_400(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "",
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        json={"caller": "+79991234567", "session_id": "vox-sess-4"},
    )

    assert response.status_code == 400


async def test_voximplant_inbound_skips_signature_when_secret_unset(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "",
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        json={
            "caller": "+79991234567",
            "called": "+79999999999",
            "session_id": "vox-sess-5",
        },
    )

    assert response.status_code == 422


async def test_voximplant_inbound_success_returns_call_id_and_ws_url(
    test_client,
    monkeypatch,
    test_assistant,
    create_phone_number,
):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "",
    )
    phone = await create_phone_number(assistant_id=test_assistant.id)

    response = await test_client.post(
        "/webhook/call/scenario",
        json={
            "caller": "+79991234567",
            "called": phone.phone_number,
            "session_id": "vox-sess-success",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert "call_id" in data
    assert "ws_url" in data
    UUID(data["call_id"])
    assert data["ws_url"].startswith("wss://")
    assert f"/api/webhook/call/{data['call_id']}/media-stream" in data["ws_url"]
    assert "?token=" in data["ws_url"]


def _stream_ws(token: str | None, via: str = "query", draining: bool = False) -> AsyncMock:
    ws = AsyncMock()
    if via == "header":
        ws.headers = {"authorization": f"Bearer {token}"} if token is not None else {}
        ws.query_params = {}
    else:
        ws.headers = {}
        ws.query_params = {"token": token} if token is not None else {}
    event = asyncio.Event()
    if draining:
        event.set()
    ws.app.state.shutdown_event = event
    return ws


async def test_media_stream_rejects_missing_token():
    ws = _stream_ws(None)
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 1008  # WS_1008_POLICY_VIOLATION


async def test_media_stream_rejects_invalid_token():
    ws = _stream_ws("not.a.valid.token")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_token_for_different_call():
    other_call_id = uuid4()
    ws = _stream_ws(create_stream_token(other_call_id))
    await handle_media_stream(uuid4(), ws)  # path call_id != token call_id
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_passes_auth_gate_with_valid_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id))
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 4004


async def test_media_stream_accepts_bearer_header_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), via="header")
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()  # passed auth via Authorization header


async def test_media_stream_rejects_header_token_for_different_call():
    ws = _stream_ws(create_stream_token(uuid4()), via="header")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_while_draining():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), draining=True)
    await handle_media_stream(call_id, ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 1013  # WS_1013_TRY_AGAIN_LATER
