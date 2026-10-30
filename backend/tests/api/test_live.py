import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import orjson
import pytest
from fastapi import WebSocketDisconnect

from src.api.live import (
    _handle_subscribe_call,
    _run_with_disconnect_detection,
    _send_processing_calls_from_db,
    _websocket_message_loop,
    listen_to_call,
)
from src.enums.common import WorkspaceRoleEnum
from src.enums.live import LiveMessageTypeEnum, WhisperDeliveryStatusEnum
from src.enums.telephony import CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.enums.websocket import WebSocketCloseEnum
from src.models.message import Message
from src.services.live import LiveConnectionManager


async def test_disconnect_detection_cancellation_drains_both_tasks():
    started = [asyncio.Event(), asyncio.Event()]
    stopped = []

    async def wait(index):
        started[index].set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(index)

    websocket = SimpleNamespace(receive=lambda: wait(1))
    task = asyncio.create_task(_run_with_disconnect_detection(wait(0), websocket))
    await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started)), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(stopped) == [0, 1]


async def test_send_processing_calls_from_db_sends_sorted_messages(
    db_session,
    create_call,
    create_call_session,
    mock_websocket,
    test_user,
):
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=test_user)
    await create_call_session(call.id, call.phone_number_id, call.workspace_id)

    message_two = Message(call_id=call.id, speaker=SpeakerEnum.ASSISTANT, content="second", sequence=2)
    message_one = Message(call_id=call.id, speaker=SpeakerEnum.CALLER, content="first", sequence=1)
    db_session.add_all([message_two, message_one])
    await db_session.commit()

    await _send_processing_calls_from_db(mock_websocket, test_user.workspace_id)

    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]

    assert payload["type"] == "call_started"
    assert payload["call_id"] == str(call.id)
    assert payload["data"]["status"] == CallStatusEnum.PROCESSING.value
    assert payload["data"]["messages"] == [
        {
            "speaker": SpeakerEnum.CALLER.value,
            "kind": MessageKindEnum.SPEECH.value,
            "message": "first",
            "interrupted": False,
            "sequence": 1,
            "audio_offset_ms": None,
            "created_at": message_one.created_at.isoformat().replace("+00:00", "Z"),
            "updated_at": message_one.updated_at.isoformat().replace("+00:00", "Z"),
            "action_outcome": None,
            "replaces_open_turn": False,
        },
        {
            "speaker": SpeakerEnum.ASSISTANT.value,
            "kind": MessageKindEnum.SPEECH.value,
            "message": "second",
            "interrupted": False,
            "sequence": 2,
            "audio_offset_ms": None,
            "created_at": message_two.created_at.isoformat().replace("+00:00", "Z"),
            "updated_at": message_two.updated_at.isoformat().replace("+00:00", "Z"),
            "action_outcome": None,
            "replaces_open_turn": False,
        },
    ]


async def test_websocket_message_loop_closes_a_revoked_session_on_the_next_ping(mock_websocket, test_user, db_session):
    auth = test_user.as_auth_context()
    mock_websocket.receive_json.side_effect = [{"type": "ping"}, WebSocketDisconnect()]
    test_user.user.is_active = False
    await db_session.commit()

    await _websocket_message_loop(mock_websocket, auth)

    mock_websocket.send_json.assert_not_called()
    assert mock_websocket.close.call_args.kwargs["code"] == WebSocketCloseEnum.AUTH_FAILED


async def test_websocket_message_loop_pong_on_ping(mock_websocket, test_user):
    mock_websocket.receive_json.side_effect = [{"type": "ping"}, WebSocketDisconnect()]

    with pytest.raises(WebSocketDisconnect):
        await _websocket_message_loop(mock_websocket, test_user.as_auth_context())

    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "pong"


async def test_listen_endpoint_rejects_unauthenticated(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=None))

    await listen_to_call(mock_websocket, call_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.AUTH_FAILED
    assert close_args["reason"] == WebSocketCloseEnum.AUTH_FAILED.reason


async def test_listen_endpoint_rejects_user_without_workspace(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=None))

    await listen_to_call(mock_websocket, call_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.AUTH_FAILED


async def test_listen_endpoint_rejects_wrong_workspace(
    monkeypatch,
    mock_websocket,
    test_user,
    create_call,
    create_test_user,
):
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=test_user)

    other_user = await create_test_user()
    assert other_user.workspace_id != test_user.workspace_id

    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=other_user.as_auth_context()))

    await listen_to_call(mock_websocket, call_id=call.id)

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.NOT_FOUND
    assert close_args["reason"] == WebSocketCloseEnum.NOT_FOUND.reason


async def test_listen_endpoint_rejects_nonexistent_call(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context()))

    await listen_to_call(mock_websocket, call_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.NOT_FOUND


async def test_listen_endpoint_rejects_non_processing_call(monkeypatch, mock_websocket, test_user, create_call):
    call = await create_call(status=CallStatusEnum.COMPLETED, owner=test_user)
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context()))

    await listen_to_call(mock_websocket, call_id=call.id)

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.CALL_NOT_ACTIVE
    assert close_args["reason"] == WebSocketCloseEnum.CALL_NOT_ACTIVE.reason


async def test_listen_endpoint_forwards_audio(monkeypatch, mock_websocket, test_user, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=test_user)
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context()))
    monkeypatch.setattr("src.api.live.accept_websocket_with_protocol", AsyncMock())

    audio_channel = f"{LiveConnectionManager.AUDIO_CHANNEL_PREFIX}{call.id}"
    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{test_user.workspace_id}"

    call_ended_event = orjson.dumps({"type": LiveMessageTypeEnum.CALL_ENDED, "call_id": str(call.id)}).decode()

    async def mock_listen():
        yield {"type": "message", "channel": audio_channel, "data": "dGVzdC1hdWRpbw=="}
        yield {"type": "message", "channel": live_channel, "data": call_ended_event}

    acks = [
        {"type": "subscribe", "channel": audio_channel, "data": 1},
        {"type": "subscribe", "channel": live_channel, "data": 2},
    ]

    mock_pubsub = MagicMock()
    mock_pubsub.subscribe = AsyncMock()
    mock_pubsub.get_message = AsyncMock(side_effect=acks)
    mock_pubsub.listen = mock_listen
    mock_pubsub.unsubscribe = AsyncMock()
    mock_pubsub.aclose = AsyncMock()

    mock_redis = MagicMock()
    mock_redis.pubsub.return_value = mock_pubsub
    mock_redis.aclose = AsyncMock()

    @asynccontextmanager
    async def mock_redis_ctx():
        yield mock_redis

    monkeypatch.setattr("src.api.live.redis_context", mock_redis_ctx)

    await listen_to_call(mock_websocket, call_id=call.id)

    calls = mock_websocket.send_json.call_args_list
    assert len(calls) == 3

    assert calls[0][0][0]["type"] == "listening_started"
    assert calls[0][0][0]["call_id"] == str(call.id)

    assert calls[1][0][0]["type"] == "audio"
    assert calls[1][0][0]["audio"] == "dGVzdC1hdWRpbw=="

    assert calls[2][0][0]["type"] == "call_ended"

    mock_pubsub.unsubscribe.assert_awaited_once()
    mock_pubsub.aclose.assert_awaited_once()


async def test_listen_endpoint_handles_websocket_disconnect(monkeypatch, mock_websocket, test_user, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=test_user)
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context()))
    monkeypatch.setattr("src.api.live.accept_websocket_with_protocol", AsyncMock())

    audio_channel = f"{LiveConnectionManager.AUDIO_CHANNEL_PREFIX}{call.id}"

    async def mock_listen():
        yield {"type": "subscribe", "channel": audio_channel, "data": None}
        raise WebSocketDisconnect()

    mock_pubsub = MagicMock()
    mock_pubsub.subscribe = AsyncMock()
    mock_pubsub.listen = mock_listen
    mock_pubsub.unsubscribe = AsyncMock()
    mock_pubsub.aclose = AsyncMock()

    mock_redis = MagicMock()
    mock_redis.pubsub.return_value = mock_pubsub
    mock_redis.aclose = AsyncMock()

    @asynccontextmanager
    async def mock_redis_ctx():
        yield mock_redis

    monkeypatch.setattr("src.api.live.redis_context", mock_redis_ctx)

    await listen_to_call(mock_websocket, call_id=call.id)

    mock_pubsub.unsubscribe.assert_awaited_once()
    mock_pubsub.aclose.assert_awaited_once()


async def test_websocket_message_loop_breaks_on_non_disconnect_error(mock_websocket, test_user):
    mock_websocket.receive_json.side_effect = RuntimeError("unexpected")

    await _websocket_message_loop(mock_websocket, test_user.as_auth_context())

    mock_websocket.send_json.assert_not_awaited()


async def test_listen_endpoint_auth_exception_closes_internal_error(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.live.authenticate_websocket", AsyncMock(side_effect=RuntimeError("DB down")))

    await listen_to_call(mock_websocket, call_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.INTERNAL_ERROR
    assert close_args["reason"] == WebSocketCloseEnum.INTERNAL_ERROR.reason


async def test_whisper_rejects_unauthenticated(test_client):
    response = await test_client.post(f"/calls/{uuid4()}/whisper", json={"request_id": str(uuid4()), "text": "Be nice"})
    assert response.status_code == 401


@pytest.mark.parametrize("role", [WorkspaceRoleEnum.VIEWER, WorkspaceRoleEnum.MEMBER], ids=["viewer", "member"])
async def test_whisper_rejects_insufficient_role(test_client, create_test_user, create_call, role, auth_headers_for):
    user = await create_test_user(workspace_role=role)
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=user)
    headers = auth_headers_for(user)

    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": str(uuid4()), "text": "Be nice"},
        headers=headers,
    )
    assert response.status_code == 403


async def test_whisper_rejects_wrong_workspace(test_client, create_test_user, create_call, auth_headers_for):
    owner = await create_test_user()
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=owner)

    other_user = await create_test_user()
    assert other_user.workspace_id != owner.workspace_id
    headers = auth_headers_for(other_user)

    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": str(uuid4()), "text": "Be nice"},
        headers=headers,
    )
    assert response.status_code == 404


async def test_whisper_rejects_nonexistent_call(test_client, auth_headers):
    response = await test_client.post(
        f"/calls/{uuid4()}/whisper",
        json={"request_id": str(uuid4()), "text": "Be nice"},
        headers=auth_headers,
    )
    assert response.status_code == 404


async def test_whisper_rejects_non_processing_call(test_client, auth_headers, create_call):
    call = await create_call(status=CallStatusEnum.COMPLETED)

    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": str(uuid4()), "text": "Be nice"},
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "активных" in response.json()["error"]["message"].lower()


async def test_whisper_rejects_empty_text(test_client, auth_headers, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)

    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": str(uuid4()), "text": ""},
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_whisper_rejects_oversized_text(test_client, auth_headers, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    long_text = "x" * 501

    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": str(uuid4()), "text": long_text},
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_whisper_publishes_to_redis(live_manager, test_client, auth_headers, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)

    listener = AsyncMock(return_value=WhisperDeliveryStatusEnum.DELIVERED)
    await live_manager.add_whisper_listener(call.id, listener, lambda: True, call.workspace_id)
    request_id = str(uuid4())
    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": request_id, "text": "Offer a discount"},
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.json() == {"request_id": request_id, "status": "delivered"}
    listener.assert_awaited_once_with("Offer a discount")
    duplicate = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": request_id, "text": "Offer a discount"},
        headers=auth_headers,
    )
    assert duplicate.json() == response.json()
    listener.assert_awaited_once()


async def test_whisper_success_admin_role(
    live_manager,
    test_client,
    create_test_user,
    create_call,
    db_session,
    auth_headers_for,
):
    user = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)

    call = await create_call(status=CallStatusEnum.PROCESSING, owner=user)
    headers = auth_headers_for(user)

    listener = AsyncMock(return_value=WhisperDeliveryStatusEnum.DELIVERED)
    await live_manager.add_whisper_listener(call.id, listener, lambda: True, call.workspace_id)
    request_id = str(uuid4())
    response = await test_client.post(
        f"/calls/{call.id}/whisper",
        json={"request_id": request_id, "text": "Wrap up"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json() == {"request_id": request_id, "status": "delivered"}
    listener.assert_awaited_once_with("Wrap up")


async def test_whisper_requires_request_identity_and_owner_availability(
    live_manager,
    test_client,
    auth_headers,
    create_call,
):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    endpoint = f"/calls/{call.id}/whisper"
    response = await test_client.post(endpoint, json={"text": "Be nice"}, headers=auth_headers)
    assert response.status_code == 422
    available = False
    listener = AsyncMock(return_value=WhisperDeliveryStatusEnum.DELIVERED)
    await live_manager.add_whisper_listener(call.id, listener, lambda: available, call.workspace_id)
    for expected in (False, True, False):
        available = expected
        response = await test_client.get(endpoint, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == {"available": expected}
    request_id = str(uuid4())
    response = await test_client.post(
        endpoint,
        json={"request_id": request_id, "text": "Be nice"},
        headers=auth_headers,
    )
    assert response.json() == {"request_id": request_id, "status": "unavailable"}
    listener.assert_not_awaited()


async def test_subscribe_call_returns_snapshot(
    db_session,
    create_call,
    create_message,
    mock_websocket,
    test_user,
    assistant_config_factory,
):
    config = assistant_config_factory(system_prompt="PRIVATE_PLATFORM_INSTRUCTIONS").model_dump(mode="json")
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        owner=test_user,
        assistant_config=config,
        assistant_config_history=[{"config": config}],
    )
    message = Message(call_id=call.id, speaker=SpeakerEnum.CALLER, content="hello", sequence=1)
    db_session.add(message)
    await create_message(call.id, sequence=2, kind=MessageKindEnum.INTERNAL, content="PRIVATE_VENDOR_RESULT")
    await create_message(
        call.id,
        sequence=3,
        speaker=SpeakerEnum.SYSTEM,
        kind=MessageKindEnum.ACTION,
        content="PRIVATE_VENDOR_RESULT",
        action_outcome={"outcome": "accepted", "summary": "legacy incomplete receipt"},
    )
    await db_session.commit()

    await _handle_subscribe_call(mock_websocket, test_user.as_auth_context(), {"call_id": str(call.id)})

    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["call_id"] == str(call.id)
    assert payload["found"] is True
    assert payload["call"]["id"] == str(call.id)
    assert [row["sequence"] for row in payload["call"]["messages"]] == [1, 3]
    assert payload["call"]["messages"][0]["content"] == "hello"
    assert payload["call"]["messages"][1]["action_outcome"] is None
    assert "PRIVATE_VENDOR_RESULT" not in orjson.dumps(payload).decode()
    for snapshot in (payload["call"]["assistant_config"], payload["call"]["assistant_config_history"][0]["config"]):
        assert "system_prompt" not in snapshot
        assert snapshot["raw_system_prompt"] == config["raw_system_prompt"]
    await db_session.refresh(call)
    assert call.assistant_config == config
    stored = await db_session.get_one(Message, message.id)
    assert stored.content == "hello"


async def test_subscribe_call_wrong_workspace(db_session, create_call, mock_websocket, test_user, create_test_user):
    other_user = await create_test_user()
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=other_user)

    await _handle_subscribe_call(mock_websocket, test_user.as_auth_context(), {"call_id": str(call.id)})

    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["found"] is False
    assert payload["call"] is None


async def test_subscribe_call_not_found(mock_websocket, test_user):
    await _handle_subscribe_call(mock_websocket, test_user.as_auth_context(), {"call_id": str(uuid4())})

    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["found"] is False
    assert payload["call"] is None


async def test_subscribe_call_invalid_uuid(mock_websocket, test_user):
    await _handle_subscribe_call(mock_websocket, test_user.as_auth_context(), {"call_id": "not-a-uuid"})

    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["found"] is False


async def test_websocket_message_loop_handles_subscribe_call(db_session, create_call, mock_websocket, test_user):
    call = await create_call(status=CallStatusEnum.COMPLETED, owner=test_user)

    mock_websocket.receive_json.side_effect = [
        {"type": "subscribe_call", "call_id": str(call.id)},
        WebSocketDisconnect(),
    ]

    with pytest.raises(WebSocketDisconnect):
        await _websocket_message_loop(mock_websocket, test_user.as_auth_context())

    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["found"] is True
