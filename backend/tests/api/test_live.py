import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import orjson
import pytest
from fastapi import FastAPI, WebSocketDisconnect
from httpx2 import ASGITransport, AsyncClient

from src.api import live
from src.api.live import (
    _handle_subscribe_call,
    _run_with_disconnect_detection,
    _send_processing_calls_from_db,
    _websocket_message_loop,
    listen_to_call,
)
from src.enums.common import TokenTypeEnum, WorkspaceRoleEnum
from src.enums.live import LiveMessageTypeEnum, WhisperDeliveryStatusEnum
from src.enums.telephony import CallOutcomeEnum, CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.enums.websocket import WebSocketCloseEnum
from src.models.call import Call
from src.models.message import Message
from src.security.jwt import create_access_token, create_demo_token, issue
from src.services.live import LiveConnectionManager
from src.services.user import UserService


@pytest.fixture
def demo_stream(monkeypatch):
    @asynccontextmanager
    async def open_stream(call, token, on_subscribe):
        inbound, outbound, events = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        await inbound.put({"type": "websocket.connect"})
        execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: call))
        cleanup = []

        @asynccontextmanager
        async def database():
            yield SimpleNamespace(execute=execute)

        class Pubsub:
            async def subscribe(self, *channels):
                await on_subscribe()

            async def get_message(self, timeout):
                return {"type": "subscribe"}

            async def listen(self):
                while True:
                    yield {"type": "message", "data": orjson.dumps(await events.get())}

            async def unsubscribe(self):
                cleanup.append("unsubscribe")

            async def aclose(self):
                cleanup.append("close")

        @asynccontextmanager
        async def redis():
            yield SimpleNamespace(pubsub=Pubsub)

        monkeypatch.setattr(live, "db_context", database)
        monkeypatch.setattr(live, "redis_context", redis)
        app = FastAPI()
        app.include_router(live.router, prefix="/api")
        call_id = call.id if call else uuid4()
        path = f"/api/live/ws/demo/{call_id}"
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 0),
            "server": ("test", 80),
            "subprotocols": ["alloya.v1", *([f"access_token.{token}"] if token else [])],
        }
        task = asyncio.create_task(app(scope, inbound.get, outbound.put))
        try:
            yield SimpleNamespace(task=task, outbound=outbound, events=events, execute=execute)
        finally:
            await inbound.put({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(task, 2)
            assert cleanup in ([], ["unsubscribe", "close"])
            assert all(statement.is_select for (statement,), _kwargs in execute.call_args_list)

    return open_stream


@pytest.fixture
def demo_http(monkeypatch, public_demo_call):
    call = public_demo_call
    execute = AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: call))

    @asynccontextmanager
    async def database():
        yield SimpleNamespace(execute=execute)

    async def cancel(_db, call_id):
        assert call_id == call.id
        if call.status in (CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED):
            call.status = CallStatusEnum.CANCELLED
            return True
        return False

    cancel = AsyncMock(side_effect=cancel)
    monkeypatch.setattr(live, "db_context", database)
    monkeypatch.setattr(live, "cancel_pending_call", cancel)
    app = FastAPI()
    app.include_router(live.router, prefix="/api")
    return SimpleNamespace(app=app, execute=execute, cancel=cancel, call=call)


@pytest.mark.parametrize("credential", ["missing", "invalid", "expired", "wrong_call", "api_key", "cookie", "query"])
async def test_demo_cancel_refuses_unscoped_credentials(demo_http, credential):
    call = demo_http.call
    token = create_demo_token(call.id)
    headers = {}
    query = ""
    if credential == "api_key":
        headers["X-API-Key"] = "alloya_synthetic_workspace_key"
    elif credential == "cookie":
        headers["Cookie"] = f"access_token={token}"
    elif credential == "query":
        query = f"?token={token}"
    elif credential != "missing":
        headers["Authorization"] = (
            "Bearer "
            + {
                "invalid": "not-a-token",
                "expired": issue(TokenTypeEnum.DEMO, call.id, timedelta(seconds=-1), {}),
                "wrong_call": create_demo_token(uuid4()),
            }[credential]
        )
    async with AsyncClient(transport=ASGITransport(app=demo_http.app), base_url="http://test") as client:
        response = await client.post(f"/api/live/demo/{call.id}/cancel{query}", headers=headers)
    assert response.status_code == 401
    demo_http.cancel.assert_not_awaited()
    demo_http.execute.assert_not_awaited()


@pytest.mark.parametrize("token_type", [kind for kind in TokenTypeEnum if kind != TokenTypeEnum.DEMO])
async def test_demo_cancel_refuses_other_jwt_types_even_for_matching_subject(demo_http, token_type):
    call = demo_http.call
    token = (
        create_access_token(call.id, call.workspace_id)
        if token_type == TokenTypeEnum.ACCESS
        else issue(token_type, call.id, timedelta(minutes=1), {})
    )
    async with AsyncClient(transport=ASGITransport(app=demo_http.app), base_url="http://test") as client:
        response = await client.post(f"/api/live/demo/{call.id}/cancel", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    demo_http.cancel.assert_not_awaited()
    demo_http.execute.assert_not_awaited()


@pytest.mark.parametrize("initial_status", list(CallStatusEnum))
async def test_demo_cancel_returns_only_current_public_data_and_is_idempotent(demo_http, initial_status):
    call = demo_http.call
    call.status = initial_status
    call.assistant_config = {"private": "prompt"}
    call.error = "private error"
    call.billed_cost = 123
    expected = (
        CallStatusEnum.CANCELLED
        if initial_status in (CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED)
        else initial_status
    )
    async with AsyncClient(transport=ASGITransport(app=demo_http.app), base_url="http://test") as client:
        for _ in range(2):
            response = await client.post(
                f"/api/live/demo/{call.id}/cancel", headers={"Authorization": f"Bearer {create_demo_token(call.id)}"}
            )
            assert response.status_code == 200
            assert response.json() == {
                "status": expected.value,
                "duration": 17,
                "summary": None,
                "sentiment": None,
                "sentiment_score": None,
                "mood_curve": None,
            }


async def test_demo_cancel_missing_call_is_not_found(demo_http):
    demo_http.execute.return_value = SimpleNamespace(scalar_one_or_none=lambda: None)
    async with AsyncClient(transport=ASGITransport(app=demo_http.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/live/demo/{demo_http.call.id}/cancel",
            headers={"Authorization": f"Bearer {create_demo_token(demo_http.call.id)}"},
        )
    assert response.status_code == 404


async def test_demo_cancel_endpoint_commits_queued_transition(test_client, create_call, db_session):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()
    for _ in range(2):
        response = await test_client.post(
            f"/live/demo/{call.id}/cancel", headers={"Authorization": f"Bearer {create_demo_token(call.id)}"}
        )
        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"
        assert "called_number" not in response.json()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_demo_cancel_rejects_real_account_and_workspace_credentials(test_client, auth_headers, api_key_headers):
    for headers in (auth_headers, api_key_headers):
        response = await test_client.post(f"/live/demo/{uuid4()}/cancel", headers=headers)
        assert response.status_code == 401


async def demo_frame(stream):
    while True:
        message = await asyncio.wait_for(stream.outbound.get(), 2)
        if message["type"] == "websocket.send":
            return orjson.loads(message["text"])
        if message["type"] == "websocket.close":
            return {"close": message["code"]}


@pytest.fixture
def public_demo_call():
    call = Call(id=uuid4(), workspace_id=uuid4(), status=CallStatusEnum.COMPLETED, duration=17)
    call.messages = [
        Message(
            call_id=call.id,
            speaker=speaker,
            kind=kind,
            content=f"row {sequence}",
            sequence=sequence,
            interrupted=False,
        )
        for sequence, speaker, kind in [
            (4, SpeakerEnum.ASSISTANT, MessageKindEnum.SPEECH),
            (0, SpeakerEnum.CALLER, MessageKindEnum.SPEECH),
            (1, SpeakerEnum.SYSTEM, MessageKindEnum.INTERNAL),
            (2, SpeakerEnum.ASSISTANT, MessageKindEnum.WHISPER),
            (3, SpeakerEnum.OPERATOR, MessageKindEnum.SPEECH),
            (5, SpeakerEnum.SYSTEM, MessageKindEnum.SPEECH),
            (6, SpeakerEnum.ASSISTANT, MessageKindEnum.INTERNAL),
            (7, SpeakerEnum.ASSISTANT, MessageKindEnum.ACTION),
        ]
    ]
    return call


@pytest.mark.parametrize("status", [CallStatusEnum.COMPLETED, CallStatusEnum.CANCELLED, CallStatusEnum.ERROR])
async def test_demo_reconnect_sends_public_terminal_history(demo_stream, public_demo_call, status):
    call = public_demo_call
    call.status = status
    call.outcome = next(iter(CallOutcomeEnum))
    call.summary = "Public summary"
    call.assistant_config = {"private": "prompt"}
    call.error = "private error"
    call.billed_cost = 123
    async with demo_stream(call, create_demo_token(call.id), AsyncMock()) as stream:
        snapshot = await demo_frame(stream)
        assert snapshot["type"] == "call_snapshot"
        assert snapshot["call_id"] == str(call.id)
        assert snapshot["found"] is True
        assert snapshot["call"] == {
            "status": status.value,
            "duration": 17,
            "summary": "Public summary",
            "sentiment": None,
            "sentiment_score": None,
            "mood_curve": None,
            "messages": [
                {
                    "speaker": "caller",
                    "kind": "speech",
                    "message": "row 0",
                    "interrupted": False,
                    "sequence": 0,
                    "updated_at": None,
                },
                {
                    "speaker": "operator",
                    "kind": "speech",
                    "message": "row 3",
                    "interrupted": False,
                    "sequence": 3,
                    "updated_at": None,
                },
                {
                    "speaker": "assistant",
                    "kind": "speech",
                    "message": "row 4",
                    "interrupted": False,
                    "sequence": 4,
                    "updated_at": None,
                },
            ],
        }
        assert await demo_frame(stream) == {"close": 1000}
        assert stream.execute.await_count == 2
        assert stream.execute.call_args.args[0]._with_options


async def test_demo_reads_terminal_state_after_confirmed_subscription(demo_stream, public_demo_call):
    call = public_demo_call
    call.status = CallStatusEnum.PROCESSING

    async def finalized_before_ack():
        call.status = CallStatusEnum.COMPLETED
        call.outcome = next(iter(CallOutcomeEnum))
        call.summary = "Completed during subscription"

    async with demo_stream(call, create_demo_token(call.id), finalized_before_ack) as stream:
        snapshot = await demo_frame(stream)
        assert snapshot["call"]["status"] == "completed"
        assert snapshot["call"]["summary"] == "Completed during subscription"
        assert await demo_frame(stream) == {"close": 1000}


async def test_demo_terminal_without_analysis_waits_for_public_final_event(demo_stream, public_demo_call):
    call = public_demo_call
    async with demo_stream(call, create_demo_token(call.id), AsyncMock()) as stream:
        snapshot = await demo_frame(stream)
        assert snapshot["call"]["status"] == "completed"
        assert snapshot["call"]["summary"] is None
        assert not stream.task.done()
        for row in call.messages:
            await stream.events.put(
                {
                    "type": "transcript_update",
                    "call_id": str(call.id),
                    "message": {
                        "speaker": row.speaker,
                        "kind": row.kind,
                        "message": row.content,
                        "sequence": row.sequence,
                        "action_outcome": {"private": "tool payload"},
                    },
                }
            )
        for sequence in [4, 0, 3]:
            frame = await demo_frame(stream)
            assert frame["message"]["sequence"] == sequence
            assert set(frame["message"]) == {"speaker", "kind", "message", "interrupted", "sequence", "updated_at"}
        await stream.events.put(
            {
                "type": "call_ended",
                "call_id": str(call.id),
                "data": {
                    "status": "completed",
                    "summary": "Final summary",
                    "sentiment": "positive",
                    "billed_cost": 999,
                    "error": "private",
                    "outcome_extracted_data": {"private": True},
                },
            }
        )
        ended = await demo_frame(stream)
        assert ended["type"] == "call_ended"
        assert ended["data"] == {
            "status": "completed",
            "duration": None,
            "summary": "Final summary",
            "sentiment": "positive",
            "sentiment_score": None,
            "mood_curve": None,
        }
        assert await demo_frame(stream) == {"close": 1000}


async def test_demo_keeps_persisted_revisions_across_snapshot_and_queued_correction(demo_stream, public_demo_call):
    call = public_demo_call
    call.status = CallStatusEnum.PROCESSING
    row = next(message for message in call.messages if message.sequence == 0)
    row.content = "Corrected before fresh read"
    row.updated_at = datetime(2026, 9, 10, 10, microsecond=2, tzinfo=UTC)
    async with demo_stream(call, create_demo_token(call.id), AsyncMock()) as stream:
        await stream.events.put(
            {
                "type": "transcript_update",
                "call_id": str(call.id),
                "message": {
                    "speaker": "caller",
                    "kind": "speech",
                    "message": "Older queued text",
                    "sequence": 0,
                    "updated_at": "2026-09-10T10:00:00.000001Z",
                },
            }
        )
        snapshot = await demo_frame(stream)
        assert snapshot["call"]["messages"][0]["message"] == row.content
        assert snapshot["call"]["messages"][0]["updated_at"] == "2026-09-10T10:00:00.000002Z"
        queued = await demo_frame(stream)
        assert queued["message"]["message"] == "Older queued text"
        assert queued["message"]["updated_at"] == "2026-09-10T10:00:00.000001Z"
        assert stream.execute.await_count == 2


@pytest.mark.parametrize("credential", ["missing", "expired", "wrong_call"])
async def test_demo_rejects_invalid_public_credentials_before_db(demo_stream, public_demo_call, credential):
    token = {
        "missing": None,
        "expired": issue(TokenTypeEnum.DEMO, public_demo_call.id, timedelta(seconds=-1), {}),
        "wrong_call": create_demo_token(uuid4()),
    }[credential]
    async with demo_stream(public_demo_call, token, AsyncMock()) as stream:
        assert await demo_frame(stream) == {"close": WebSocketCloseEnum.AUTH_FAILED}
        stream.execute.assert_not_awaited()


async def test_demo_missing_call_rejects_before_subscription(demo_stream, public_demo_call):
    subscribed = AsyncMock()
    async with demo_stream(public_demo_call, create_demo_token(public_demo_call.id), subscribed) as stream:
        stream.execute.return_value = SimpleNamespace(scalar_one_or_none=lambda: None)
        assert await demo_frame(stream) == {"close": WebSocketCloseEnum.NOT_FOUND}
        subscribed.assert_not_awaited()


async def test_demo_pending_analysis_stream_has_bounded_lifetime(monkeypatch, demo_stream, public_demo_call):
    monkeypatch.setattr("src.api.live.DEMO_TOKEN_TTL", timedelta(0))
    async with demo_stream(public_demo_call, create_demo_token(public_demo_call.id), AsyncMock()) as stream:
        snapshot = await demo_frame(stream)
        assert snapshot["call"]["status"] == "completed"
        assert snapshot["call"]["summary"] is None
        assert await demo_frame(stream) == {"close": WebSocketCloseEnum.STREAM_UNAVAILABLE}


async def test_demo_queued_disconnect_and_reconnect_never_mutate_call(demo_stream, public_demo_call):
    call = public_demo_call
    call.status = CallStatusEnum.QUEUED
    for _ in range(2):
        async with demo_stream(call, create_demo_token(call.id), AsyncMock()) as stream:
            assert (await demo_frame(stream))["call"]["status"] == "queued"
        assert call.status == CallStatusEnum.QUEUED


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

    # Add messages out of order to ensure sorting by sequence.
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
    await UserService(db_session).deactivate_user(test_user.user.id)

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
    # Auth fails — authenticate_websocket returns None.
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
    # Create a call owned by test_user.
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=test_user)

    # Create a different user (in a different workspace).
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

    # Simulate Pub/Sub messages: one audio, then a call_ended to terminate the loop.
    call_ended_event = orjson.dumps({"type": LiveMessageTypeEnum.CALL_ENDED, "call_id": str(call.id)}).decode()

    async def mock_listen():
        # Audio message.
        yield {"type": "message", "channel": audio_channel, "data": "dGVzdC1hdWRpbw=="}
        # Call ended via live channel.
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

    # Should have sent: listening_started, audio, call_ended.
    calls = mock_websocket.send_json.call_args_list
    assert len(calls) == 3

    # First: listening_started.
    assert calls[0][0][0]["type"] == "listening_started"
    assert calls[0][0][0]["call_id"] == str(call.id)

    # Second: audio forwarded.
    assert calls[1][0][0]["type"] == "audio"
    assert calls[1][0][0]["audio"] == "dGVzdC1hdWRpbw=="

    # Third: call_ended.
    assert calls[2][0][0]["type"] == "call_ended"

    # Pub/Sub cleanup was called.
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

    # Should not raise — disconnect is handled gracefully.
    await listen_to_call(mock_websocket, call_id=call.id)

    # Pub/Sub cleanup was called despite the disconnect.
    mock_pubsub.unsubscribe.assert_awaited_once()
    mock_pubsub.aclose.assert_awaited_once()


async def test_websocket_message_loop_breaks_on_non_disconnect_error(mock_websocket, test_user):
    mock_websocket.receive_json.side_effect = RuntimeError("unexpected")

    # Should complete without raising.
    await _websocket_message_loop(mock_websocket, test_user.as_auth_context())

    # No pong sent since we never got a valid message.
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

    # Different workspace.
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
    await db_session.commit()

    await _handle_subscribe_call(mock_websocket, test_user.as_auth_context(), {"call_id": str(call.id)})

    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["call_id"] == str(call.id)
    assert payload["found"] is True
    assert payload["call"]["id"] == str(call.id)
    assert len(payload["call"]["messages"]) == 1
    assert payload["call"]["messages"][0]["content"] == "hello"
    for snapshot in (payload["call"]["assistant_config"], payload["call"]["assistant_config_history"][0]["config"]):
        assert "system_prompt" not in snapshot
        assert snapshot["raw_system_prompt"] == config["raw_system_prompt"]
    await db_session.refresh(call)
    assert call.assistant_config == config


async def test_subscribe_call_wrong_workspace(db_session, create_call, mock_websocket, test_user, create_test_user):
    other_user = await create_test_user()
    call = await create_call(status=CallStatusEnum.PROCESSING, owner=other_user)

    # test_user's workspace differs from other_user's workspace.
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

    # Should have sent a call_snapshot response.
    mock_websocket.send_json.assert_called_once()
    payload = mock_websocket.send_json.call_args[0][0]
    assert payload["type"] == "call_snapshot"
    assert payload["found"] is True
