import time
from uuid import UUID

import orjson

from src.enums.telephony import CallStatusEnum, TelephonyProviderEnum
from src.handlers.call_helpers.telephony import livekit_bridge as lb
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.utils.webhook_signing import compute_signature

_SECRET_PATH = "src.handlers.call_helpers.telephony.livekit_webhook.CONFIG.LIVEKIT_WEBHOOK_SECRET"


def _body(**fields) -> bytes:
    return orjson.dumps(fields)


def _signed(secret: str, body: bytes, ts: str | None = None) -> dict:
    ts = ts or str(int(time.time()))
    return {
        "Content-Type": "application/json",
        "X-Alloya-Timestamp": ts,
        "X-Alloya-Signature": compute_signature(secret, ts, body),
    }


async def test_livekit_inbound_unsigned_returns_401_when_secret_configured(test_client, monkeypatch):
    monkeypatch.setattr(_SECRET_PATH, "lk-secret")
    response = await test_client.post(
        "/webhook/call/attach",
        json={
            "caller": "+79991234567",
            "called": "+74951234567",
            "session_id": "lk-room-1",
        },
    )
    assert response.status_code == 401


async def test_livekit_inbound_rejected_when_secret_unset(test_client, monkeypatch):
    monkeypatch.setattr(_SECRET_PATH, "")
    body = _body(caller="+79991234567", called="+74951234567", session_id="lk-room-noenv")
    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed("anything", body))
    assert response.status_code == 401


async def test_livekit_inbound_stale_timestamp_rejected(test_client, monkeypatch, test_assistant, create_phone_number):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    phone = await create_phone_number(assistant_id=test_assistant.id, provider=TelephonyProviderEnum.LIVEKIT)
    body = _body(caller="+79991234567", called=phone.phone_number, session_id="lk-stale")
    stale_ts = str(int(time.time()) - 4000)  # well outside the 300s tolerance
    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body, ts=stale_ts))
    assert response.status_code == 401


async def test_livekit_inbound_tampered_body_rejected(test_client, monkeypatch, test_assistant, create_phone_number):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    phone = await create_phone_number(assistant_id=test_assistant.id, provider=TelephonyProviderEnum.LIVEKIT)
    headers = _signed(secret, _body(caller="+79991234567", called=phone.phone_number, session_id="original"))
    tampered = _body(caller="+79991234567", called=phone.phone_number, session_id="tampered")
    response = await test_client.post("/webhook/call/attach", content=tampered, headers=headers)
    assert response.status_code == 401


async def test_livekit_inbound_malformed_body_returns_400(test_client, monkeypatch):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    body = _body(caller="+79991234567", session_id="lk-room-2")  # missing 'called'
    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body))
    assert response.status_code == 400  # passes auth, then fails validation


async def test_livekit_inbound_success_returns_call_id_and_ws_url(
    test_client,
    monkeypatch,
    test_assistant,
    create_phone_number,
):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    monkeypatch.setattr("src.api.webhook.CONFIG.LIVEKIT_BACKEND_BASE_URL", "http://alloya-backend:8000")
    phone = await create_phone_number(assistant_id=test_assistant.id, provider=TelephonyProviderEnum.LIVEKIT)
    body = _body(caller="+79991234567", called=phone.phone_number, session_id="lk-room-success")

    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body))

    assert response.status_code == 200
    data = response.json()
    UUID(data["call_id"])
    assert data["ws_url"] == f"ws://alloya-backend:8000/api/webhook/call/{data['call_id']}/media-stream"
    assert "?token=" not in data["ws_url"]
    assert data["stream_token"]


async def test_livekit_inbound_normalizes_called_without_plus(
    test_client,
    monkeypatch,
    test_assistant,
    create_phone_number,
):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    phone = await create_phone_number(assistant_id=test_assistant.id, provider=TelephonyProviderEnum.LIVEKIT)
    bare = phone.phone_number.lstrip("+")
    assert bare != phone.phone_number  # sanity: the fixture number is stored E.164 (+...)
    body = _body(caller="79991234567", called=bare, session_id="lk-no-plus")

    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body))

    assert response.status_code == 200  # matched the +-stored phone despite the missing +
    UUID(response.json()["call_id"])


async def test_livekit_inbound_accepts_real_bridge_signature(
    test_client,
    monkeypatch,
    test_assistant,
    create_phone_number,
):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_bridge.CONFIG.LIVEKIT_WEBHOOK_SECRET", secret)
    phone = await create_phone_number(assistant_id=test_assistant.id, provider=TelephonyProviderEnum.LIVEKIT)
    body, headers = lb.build_inbound_request("+79991234567", phone.phone_number, "lk-e2e")

    response = await test_client.post("/webhook/call/attach", content=body, headers=headers)
    assert response.status_code == 200
    UUID(response.json()["call_id"])


async def test_livekit_inbound_attaches_to_existing_outbound_call(test_client, monkeypatch, create_call):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    call = await create_call(status=CallStatusEnum.PROCESSING)  # OUTGOING by default
    body = _body(caller="+79991234567", called="+74951234567", session_id=outbound_room_name(call.id))

    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body))

    assert response.status_code == 200
    data = response.json()
    assert data["call_id"] == str(call.id)  # attached to the existing call, did not create a new one
    assert f"/api/webhook/call/{call.id}/media-stream" in data["ws_url"]
    assert "?token=" not in data["ws_url"]
    assert data["stream_token"]


async def test_livekit_inbound_attaches_outbound_with_empty_sip_attrs(test_client, monkeypatch, create_call):
    secret = "lk-secret"
    monkeypatch.setattr(_SECRET_PATH, secret)
    call = await create_call(status=CallStatusEnum.PROCESSING)  # OUTGOING by default
    body = _body(caller="", called="", session_id=outbound_room_name(call.id))

    response = await test_client.post("/webhook/call/attach", content=body, headers=_signed(secret, body))

    assert response.status_code == 200
    assert response.json()["call_id"] == str(call.id)
