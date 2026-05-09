import hashlib
import hmac
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import orjson

from src.api.webhooks import handle_media_stream
from src.security.jwt import create_stream_token


async def test_twilio_inbound_unsigned_returns_401_when_secret_configured(test_client, monkeypatch):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "secret-token")

    response = await test_client.post(
        "/webhook/call/incoming",
        data={"From": "+79991234567", "To": "+74951234567", "CallSid": "CA0001"},
    )

    assert response.status_code == 401


async def test_twilio_inbound_skips_signature_when_token_unset(test_client, monkeypatch):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "")

    response = await test_client.post(
        "/webhook/call/incoming",
        data={"From": "+79991234567", "To": "+79999999999", "CallSid": "CA0002"},
    )

    # 200 + TwiML even on rejection — the contract is "speak the error and hang up".
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    assert "<Hangup" in response.text


async def test_twilio_inbound_missing_form_field_returns_422(test_client, monkeypatch):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "")

    response = await test_client.post(
        "/webhook/call/incoming",
        data={"From": "+79991234567"},
    )

    assert response.status_code == 422


def _voximplant_signature(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def test_voximplant_inbound_unsigned_returns_401_when_secret_configured(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "vox-secret",
    )

    response = await test_client.post(
        "/webhook/call/scenario",
        json={"caller": "+79991234567", "called": "+74951234567", "session_id": "vox-sess-1"},
    )

    assert response.status_code == 401


async def test_voximplant_inbound_wrong_signature_returns_401(test_client, monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call_helpers.telephony.voximplant_webhook.CONFIG.VOXIMPLANT_WEBHOOK_SECRET",
        "vox-secret",
    )
    body = orjson.dumps({"caller": "+79991234567", "called": "+74951234567", "session_id": "vox-sess-2"})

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
    body = orjson.dumps({"caller": "+79991234567", "called": "+79999999999", "session_id": "vox-sess-3"})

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
        json={"caller": "+79991234567", "called": "+79999999999", "session_id": "vox-sess-5"},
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


async def test_outgoing_webhook_rejects_unsigned_when_token_configured(test_client, monkeypatch, create_call):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "secret-token")
    call = await create_call()

    response = await test_client.post(f"/webhook/call/{call.id}/outgoing")

    assert response.status_code == 401


async def test_outgoing_webhook_returns_twiml_when_token_unset(test_client, monkeypatch, create_call):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "")
    call = await create_call()

    response = await test_client.post(f"/webhook/call/{call.id}/outgoing")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")


async def test_amd_webhook_rejects_unsigned_when_token_configured(test_client, monkeypatch, create_call):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "secret-token")
    call = await create_call()

    response = await test_client.post(
        f"/webhook/call/{call.id}/amd",
        data={"AnsweredBy": "human", "MachineDetectionDuration": "1500"},
    )

    assert response.status_code == 401


async def test_amd_webhook_accepts_when_token_unset(test_client, monkeypatch, create_call):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.twilio_webhook.CONFIG.TWILIO_AUTH_TOKEN", "")
    call = await create_call()

    response = await test_client.post(
        f"/webhook/call/{call.id}/amd",
        data={"AnsweredBy": "human", "MachineDetectionDuration": "1500"},
    )

    assert response.status_code == 204


def _stream_ws(token: str | None) -> AsyncMock:
    ws = AsyncMock()
    ws.query_params = {"token": token} if token is not None else {}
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
    # Valid token but call doesn't exist → handler reaches the DB lookup and closes 4004.
    # The signal we want: accept() WAS called (auth passed), close code is 4004 (not found),
    # not 1008 (policy violation).
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id))
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 4004
