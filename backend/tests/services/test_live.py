import asyncio
import contextlib
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.live import LiveMessageTypeEnum, WhisperDeliveryStatusEnum
from src.enums.telephony import CallStatusEnum
from src.infrastructure.db import db_context
from src.models.call import Call
from src.schemas.live_events import (
    BaseLiveEvent,
    LiveCallEndedData,
    LiveCallEndedEvent,
    LiveCallStartedData,
    LiveCallStartedEvent,
    LiveCallStatusUpdateData,
    LiveCallStatusUpdateEvent,
    LiveDocumentFailedEvent,
    LiveDocumentReadyEvent,
    LiveTranscriptMessage,
    LiveTranscriptUpdateEvent,
    WhisperCommand,
)
from src.services.call_state import cancel_pending_call, claim_call_for_dialing
from src.services.live import LiveConnectionManager, publish_workspace_event


async def test_whisper_receipts_preserve_actual_delivery_status_and_fail_closed():
    for outcome in WhisperDeliveryStatusEnum:
        manager = LiveConnectionManager()
        call_id = uuid4()
        listener = AsyncMock(return_value=outcome)
        request = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text="Подсказка")
        await manager.add_whisper_listener(call_id, listener, lambda: True, request.workspace_id)
        reply = await manager._deliver_whisper(str(call_id), request)
        assert reply.request_id == request.request_id
        assert reply.status is outcome
        listener.assert_awaited_once_with(request.text)

    for available, error, expected in (
        (False, None, WhisperDeliveryStatusEnum.UNAVAILABLE),
        (True, RuntimeError("provider rejected"), WhisperDeliveryStatusEnum.FAILED),
        (True, TimeoutError(), WhisperDeliveryStatusEnum.TIMEOUT),
        (True, None, WhisperDeliveryStatusEnum.FAILED),
    ):
        manager = LiveConnectionManager()
        listener = AsyncMock(return_value=None, side_effect=error)
        await manager.add_whisper_listener(call_id, listener, partial(bool, available), request.workspace_id)
        reply = await manager._deliver_whisper(str(call_id), request)
        assert reply.status is expected
        assert listener.await_count == int(available)


async def test_whisper_retry_shares_pending_and_settled_receipt_without_reinjection():
    manager = LiveConnectionManager()
    entered, release = asyncio.Event(), asyncio.Event()
    call_id = uuid4()
    request = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text="Подсказка")

    async def inject(_text):
        entered.set()
        await release.wait()
        return WhisperDeliveryStatusEnum.DELIVERED

    listener = AsyncMock(side_effect=inject)
    await manager.add_whisper_listener(call_id, listener, lambda: True, request.workspace_id)
    wrong_workspace = await manager._deliver_whisper(str(call_id), request.model_copy(update={"workspace_id": uuid4()}))
    assert wrong_workspace.status is WhisperDeliveryStatusEnum.UNAVAILABLE
    assert wrong_workspace.available is False
    listener.assert_not_awaited()
    first = asyncio.create_task(manager._deliver_whisper(str(call_id), request))
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(manager._deliver_whisper(str(call_id), request))
    release.set()
    replies = await asyncio.wait_for(asyncio.gather(first, second), 1)
    assert all(reply.status is WhisperDeliveryStatusEnum.DELIVERED for reply in replies)
    listener.assert_awaited_once()
    changed = await manager._deliver_whisper(str(call_id), request.model_copy(update={"text": "Другое"}))
    assert changed.status is WhisperDeliveryStatusEnum.FAILED
    await manager.remove_whisper_listener(call_id, listener)
    replay = await manager._deliver_whisper(str(call_id), request)
    assert replay.status is WhisperDeliveryStatusEnum.DELIVERED
    assert replay.available is False
    assert await manager._deliver_whisper(str(uuid4()), request) is None
    listener.assert_awaited_once()


async def test_whisper_capacity_never_evicts_an_active_receipt(monkeypatch):
    manager = LiveConnectionManager()
    monkeypatch.setattr("src.services.live.WHISPER_RECEIPT_LIMIT", 1)
    entered, release = asyncio.Event(), asyncio.Event()
    request = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text="Подсказка")
    call_id = uuid4()

    async def inject(_text):
        entered.set()
        await release.wait()
        return WhisperDeliveryStatusEnum.DELIVERED

    listener = AsyncMock(side_effect=inject)
    await manager.add_whisper_listener(call_id, listener, lambda: True, request.workspace_id)
    first = asyncio.create_task(manager._deliver_whisper(str(call_id), request))
    await asyncio.wait_for(entered.wait(), 1)
    monkeypatch.setattr("src.services.live.monotonic", lambda: 1e15)
    try:
        extra = await manager._deliver_whisper(str(call_id), request.model_copy(update={"request_id": uuid4()}))
        assert extra.status is WhisperDeliveryStatusEnum.UNAVAILABLE
        duplicate = asyncio.create_task(manager._deliver_whisper(str(call_id), request))
        release.set()
        replies = await asyncio.wait_for(asyncio.gather(first, duplicate), 1)
        assert all(reply.status is WhisperDeliveryStatusEnum.DELIVERED for reply in replies)
        listener.assert_awaited_once()
    finally:
        release.set()
        await first


async def test_whisper_probe_checks_owner_without_injecting_and_delivery_timeout_is_bounded():
    manager = LiveConnectionManager()
    manager.WHISPER_DELIVERY_TIMEOUT = 0.01
    call_id = uuid4()
    available = True
    listener = AsyncMock(side_effect=lambda _text: None)
    probe = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text=None)
    await manager.add_whisper_listener(call_id, listener, lambda: available, probe.workspace_id)
    for expected in (True, False):
        available = expected
        reply = await manager._deliver_whisper(str(call_id), probe)
        assert reply.available is expected
        assert reply.status is None
    listener.assert_not_awaited()
    available = True
    cancelled = asyncio.Event()

    async def stall(_text):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    listener.side_effect = stall
    reply = await asyncio.wait_for(
        manager._deliver_whisper(str(call_id), probe.model_copy(update={"text": "Подсказка"})), 1
    )
    assert reply.status is WhisperDeliveryStatusEnum.TIMEOUT
    assert cancelled.is_set()


async def test_whisper_subscriber_keeps_receiving_and_stop_drains_delivery_tasks(monkeypatch):
    manager = LiveConnectionManager()
    entered, cancelled = asyncio.Event(), asyncio.Event()
    call_id = uuid4()
    request = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text="Подсказка")

    async def stall(_text):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    await manager.add_whisper_listener(call_id, stall, lambda: True, request.workspace_id)

    async def events():
        yield {
            "type": "pmessage",
            "channel": f"{manager.WHISPER_CHANNEL_PREFIX}{call_id}",
            "data": request.model_dump_json(),
        }
        await entered.wait()
        yield {"type": "pmessage", "channel": f"{manager.CHANNEL_PREFIX}ws:workspace", "data": '{"type":"later"}'}

    deliver = AsyncMock()
    monkeypatch.setattr(manager, "_deliver_to_local_connections", deliver)
    await asyncio.wait_for(manager._listen(SimpleNamespace(listen=events)), 1)
    deliver.assert_awaited_once_with("workspace", {"type": "later"})
    await asyncio.wait_for(manager.stop(), 1)
    assert cancelled.is_set()
    assert not manager._whisper_tasks


@pytest.mark.parametrize("duplicate", [False, True])
async def test_whisper_burst_is_bounded_before_task_creation(monkeypatch, duplicate):
    manager = LiveConnectionManager()
    entered, release = asyncio.Event(), asyncio.Event()
    call_id, workspace_id = uuid4(), uuid4()
    request = WhisperCommand(request_id=uuid4(), workspace_id=workspace_id, text="Подсказка")
    requests = [request if duplicate else request.model_copy(update={"request_id": uuid4()}) for _ in range(600)]

    async def inject(_text):
        entered.set()
        await release.wait()
        return WhisperDeliveryStatusEnum.DELIVERED

    listener = AsyncMock(side_effect=inject)
    await manager.add_whisper_listener(call_id, listener, lambda: True, workspace_id)
    publish = AsyncMock()

    @contextlib.asynccontextmanager
    async def reply_redis():
        yield SimpleNamespace(publish=publish)

    monkeypatch.setattr("src.services.live.redis_context", reply_redis)
    deliver = AsyncMock()
    monkeypatch.setattr(manager, "_deliver_to_local_connections", deliver)

    async def events():
        for command in requests:
            yield {
                "type": "pmessage",
                "channel": f"{manager.WHISPER_CHANNEL_PREFIX}{call_id}",
                "data": command.model_dump_json(),
            }
        yield {"type": "pmessage", "channel": f"{manager.CHANNEL_PREFIX}ws:workspace", "data": '{"type":"later"}'}

    try:
        await asyncio.wait_for(manager._listen(SimpleNamespace(listen=events)), 1)
        await asyncio.wait_for(entered.wait(), 1)
        assert len(manager._whisper_tasks) == 128
        assert len(manager._whisper_receipts) == (1 if duplicate else 128)
        deliver.assert_awaited_once_with("workspace", {"type": "later"})
        publish.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*manager._whisper_tasks), 1)
        await manager.stop()

    assert listener.await_count == (1 if duplicate else 128)
    assert publish.await_count == 128
    assert {call.args[0] for call in publish.await_args_list} == {
        f"{manager.WHISPER_REPLY_PREFIX}{call_id}:{command.request_id}" for command in requests[:128]
    }
    assert all('"status":"delivered"' in call.args[1] for call in publish.await_args_list)
    assert not manager._whisper_tasks


async def test_whisper_listener_skips_other_pods_but_replays_after_unregister(monkeypatch):
    manager = LiveConnectionManager()
    call_id = uuid4()
    request = WhisperCommand(request_id=uuid4(), workspace_id=uuid4(), text="Подсказка")
    listener = AsyncMock(return_value=WhisperDeliveryStatusEnum.DELIVERED)
    await manager.add_whisper_listener(call_id, listener, lambda: True, request.workspace_id)
    await manager._deliver_whisper(str(call_id), request)
    await manager.remove_whisper_listener(call_id, listener)
    publish = AsyncMock()

    @contextlib.asynccontextmanager
    async def reply_redis():
        yield SimpleNamespace(publish=publish)

    monkeypatch.setattr("src.services.live.redis_context", reply_redis)
    serve = AsyncMock(wraps=manager._serve_whisper)
    monkeypatch.setattr(manager, "_serve_whisper", serve)

    async def events():
        for target in (uuid4(), call_id):
            yield {
                "type": "pmessage",
                "channel": f"{manager.WHISPER_CHANNEL_PREFIX}{target}",
                "data": request.model_dump_json(),
            }

    await asyncio.wait_for(manager._listen(SimpleNamespace(listen=events)), 1)
    await asyncio.wait_for(asyncio.gather(*manager._whisper_tasks), 1)
    await manager.stop()
    serve.assert_awaited_once_with(str(call_id), request.model_dump_json())
    publish.assert_awaited_once()
    assert '"status":"delivered"' in publish.await_args.args[1]
    assert '"available":false' in publish.await_args.args[1]
    listener.assert_awaited_once()


async def test_connect(live_manager, mock_websocket):
    workspace_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    assert str(workspace_id) in live_manager.active_connections
    assert mock_websocket in live_manager.active_connections[str(workspace_id)]


async def test_connect_multiple_sockets_same_workspace(live_manager):
    workspace_id = uuid4()
    ws1 = AsyncMock()
    ws2 = AsyncMock()

    await live_manager.connect(ws1, workspace_id)
    await live_manager.connect(ws2, workspace_id)

    assert len(live_manager.active_connections[str(workspace_id)]) == 2


async def test_disconnect(live_manager, mock_websocket):
    workspace_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)
    await live_manager.disconnect(mock_websocket, workspace_id)

    assert str(workspace_id) not in live_manager.active_connections


async def test_disconnect_one_of_multiple(live_manager):
    workspace_id = uuid4()
    ws1 = AsyncMock()
    ws2 = AsyncMock()

    await live_manager.connect(ws1, workspace_id)
    await live_manager.connect(ws2, workspace_id)
    await live_manager.disconnect(ws1, workspace_id)

    assert str(workspace_id) in live_manager.active_connections
    assert len(live_manager.active_connections[str(workspace_id)]) == 1
    assert ws2 in live_manager.active_connections[str(workspace_id)]


async def test_publish_workspace_event_delivers_to_local_connections(live_manager, mock_websocket):
    workspace_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="test.pdf")
    await publish_workspace_event(workspace_id, event)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    delivered = mock_websocket.send_json.call_args[0][0]
    assert delivered["type"] == LiveMessageTypeEnum.DOCUMENT_READY
    assert delivered["filename"] == "test.pdf"


async def test_publish_workspace_event_multiple_connections(live_manager):
    workspace_id = uuid4()
    ws1 = AsyncMock()
    ws2 = AsyncMock()

    await live_manager.connect(ws1, workspace_id)
    await live_manager.connect(ws2, workspace_id)

    event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="test.pdf")
    await publish_workspace_event(workspace_id, event)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    ws1.send_json.assert_called_once()
    ws2.send_json.assert_called_once()


async def test_publish_workspace_event_removes_dead_connections(live_manager):
    workspace_id = uuid4()
    good_ws = AsyncMock()
    bad_ws = AsyncMock()
    bad_ws.send_json.side_effect = Exception("Connection closed")

    await live_manager.connect(good_ws, workspace_id)
    await live_manager.connect(bad_ws, workspace_id)

    event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="test.pdf")
    await publish_workspace_event(workspace_id, event)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    assert bad_ws not in live_manager.active_connections[str(workspace_id)]
    assert good_ws in live_manager.active_connections[str(workspace_id)]


async def test_publish_workspace_event_call_started(live_manager, mock_websocket):
    workspace_id = uuid4()
    call_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveCallStartedEvent(
        call_id=str(call_id),
        data=LiveCallStartedData(called_number="+1234567890", direction="outgoing"),
    )
    await publish_workspace_event(workspace_id, event)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called()
    call_args = mock_websocket.send_json.call_args[0][0]
    assert call_args["type"] == LiveMessageTypeEnum.CALL_STARTED
    assert call_args["call_id"] == str(call_id)
    assert call_args["data"]["called_number"] == "+1234567890"


async def test_publish_workspace_event_call_ended(live_manager, mock_websocket):
    workspace_id = uuid4()
    call_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveCallEndedEvent(
        call_id=str(call_id),
        data=LiveCallEndedData(
            status="completed",
            duration=120,
            summary="Customer inquired about billing",
            sentiment_score=0.5,
        ),
    )
    await publish_workspace_event(workspace_id, event)

    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    call_args = mock_websocket.send_json.call_args[0][0]
    assert call_args["type"] == LiveMessageTypeEnum.CALL_ENDED
    assert call_args["data"]["summary"] == "Customer inquired about billing"
    assert call_args["data"]["sentiment_score"] == 0.5


async def test_publish_workspace_event_transcript_update(live_manager, mock_websocket):
    workspace_id = uuid4()
    call_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveTranscriptUpdateEvent(
        call_id=str(call_id),
        message=LiveTranscriptMessage(speaker="caller", message="Здравствуй"),
    )
    await publish_workspace_event(workspace_id, event)

    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    call_args = mock_websocket.send_json.call_args[0][0]
    assert call_args["type"] == LiveMessageTypeEnum.TRANSCRIPT_UPDATE
    assert call_args["message"]["speaker"] == "caller"
    assert call_args["message"]["message"] == "Здравствуй"


async def test_publish_workspace_event_status_update(live_manager, mock_websocket):
    workspace_id = uuid4()
    call_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveCallStatusUpdateEvent(call_id=str(call_id), data=LiveCallStatusUpdateData(billed_cost=123))
    await publish_workspace_event(workspace_id, event)

    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    call_args = mock_websocket.send_json.call_args[0][0]
    assert call_args["type"] == LiveMessageTypeEnum.CALL_STATUS_UPDATE
    assert call_args["data"]["billed_cost"] == 123


async def test_publish_workspace_event_document_ready(live_manager, mock_websocket):
    workspace_id = uuid4()
    doc_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    event = LiveDocumentReadyEvent(
        document_id=str(doc_id),
        filename="faq.pdf",
    )
    await publish_workspace_event(workspace_id, event)

    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    call_args = mock_websocket.send_json.call_args[0][0]
    assert call_args["type"] == LiveMessageTypeEnum.DOCUMENT_READY
    assert call_args["document_id"] == str(doc_id)
    assert call_args["filename"] == "faq.pdf"


async def test_publish_workspace_event_uses_redis_context(live_manager, mock_websocket):
    workspace_id = uuid4()
    await live_manager.connect(mock_websocket, workspace_id)

    # If redis_context works, the event reaches local connections via Pub/Sub.
    event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="pool.pdf")
    await publish_workspace_event(workspace_id, event)

    await asyncio.sleep(0.1)

    mock_websocket.send_json.assert_called_once()
    delivered = mock_websocket.send_json.call_args[0][0]
    assert delivered["filename"] == "pool.pdf"


async def test_publish_workspace_event_suppresses_exceptions():
    mock_redis = AsyncMock()
    mock_redis.publish.side_effect = ConnectionError("Redis is down")
    mock_redis.aclose = AsyncMock()

    async def mock_redis_context():
        yield mock_redis

    with patch("src.services.live.redis_context", side_effect=mock_redis_context):
        # Should not raise.
        event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="test.pdf")
        await publish_workspace_event(uuid4(), event)


@pytest.mark.parametrize(
    "event",
    [
        LiveDocumentReadyEvent(document_id="123", filename="test.pdf"),
        LiveDocumentFailedEvent(document_id="123", filename="test.pdf", error="fail"),
        LiveCallStartedEvent(call_id="123", data=LiveCallStartedData(called_number="+1", direction="outgoing")),
        LiveCallEndedEvent(call_id="123", data=LiveCallEndedData(status="completed")),
        LiveCallStatusUpdateEvent(call_id="123", data=LiveCallStatusUpdateData(billed_cost=1)),
        LiveTranscriptUpdateEvent(call_id="123", message=LiveTranscriptMessage(speaker="caller", message="hi")),
    ],
    ids=["doc_ready", "doc_failed", "call_started", "call_ended", "status_update", "transcript"],
)
def test_event_auto_generates_timestamp(event: BaseLiveEvent):
    assert event.timestamp
    assert "T" in event.timestamp


def test_event_preserves_explicit_timestamp():
    event = LiveDocumentReadyEvent(document_id="123", filename="test.pdf", timestamp="2026-01-01T00:00:00Z")
    assert event.timestamp == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    ("event", "expected_type"),
    [
        (
            LiveCallStartedEvent(call_id="1", data=LiveCallStartedData(called_number="+1", direction="outgoing")),
            LiveMessageTypeEnum.CALL_STARTED,
        ),
        (
            LiveCallEndedEvent(call_id="1", data=LiveCallEndedData(status="completed")),
            LiveMessageTypeEnum.CALL_ENDED,
        ),
        (
            LiveCallStatusUpdateEvent(call_id="1", data=LiveCallStatusUpdateData(billed_cost=1)),
            LiveMessageTypeEnum.CALL_STATUS_UPDATE,
        ),
        (
            LiveTranscriptUpdateEvent(call_id="1", message=LiveTranscriptMessage(speaker="caller", message="hi")),
            LiveMessageTypeEnum.TRANSCRIPT_UPDATE,
        ),
        (
            LiveDocumentReadyEvent(document_id="1", filename="test.pdf"),
            LiveMessageTypeEnum.DOCUMENT_READY,
        ),
        (
            LiveDocumentFailedEvent(document_id="1", filename="test.pdf", error="fail"),
            LiveMessageTypeEnum.DOCUMENT_FAILED,
        ),
    ],
    ids=["call_started", "call_ended", "status_update", "transcript", "doc_ready", "doc_failed"],
)
def test_event_type_is_set_automatically(event: BaseLiveEvent, expected_type: LiveMessageTypeEnum):
    assert event.type == expected_type


@pytest.mark.parametrize(
    ("event", "expected_keys"),
    [
        (
            LiveCallEndedEvent(
                call_id="abc",
                data=LiveCallEndedData(status="completed", duration=120, recording_peaks=[0.1, 0.5]),
            ),
            {"type", "call_id", "data", "timestamp"},
        ),
        (
            LiveDocumentReadyEvent(document_id="abc", filename="test.pdf"),
            {"type", "document_id", "filename", "timestamp"},
        ),
    ],
    ids=["call_ended", "doc_ready"],
)
def test_event_model_dump_produces_json_serializable_dict(event: BaseLiveEvent, expected_keys: set):
    payload = event.model_dump(mode="json")
    assert set(payload.keys()) == expected_keys
    assert "timestamp" in payload


async def test_valkey_connection(live_manager):
    assert live_manager._subscriber_task is not None


async def test_publish_via_valkey_pubsub(live_manager):
    workspace_id = uuid4()
    ws = AsyncMock()
    await live_manager.connect(ws, workspace_id)

    event = LiveDocumentReadyEvent(document_id=str(uuid4()), filename="test.pdf")
    await publish_workspace_event(workspace_id, event)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    ws.send_json.assert_called()
    delivered = ws.send_json.call_args[0][0]
    assert delivered["filename"] == "test.pdf"


async def test_publish_audio_publishes_to_correct_channel(live_manager, redis_client):
    call_id = uuid4()
    audio_b64 = "SGVsbG8gV29ybGQ="  # base64 "Hello World"

    # Subscribe to the expected channel so we can verify delivery.
    pubsub = redis_client.pubsub()
    channel = f"{live_manager.AUDIO_CHANNEL_PREFIX}{call_id}"
    await pubsub.subscribe(channel)
    # Consume the subscribe confirmation message.
    await pubsub.get_message(timeout=1)

    await live_manager.publish_audio(call_id, audio_b64)

    # Give Pub/Sub time to deliver the message.
    await asyncio.sleep(0.1)

    message = await pubsub.get_message(timeout=1)
    assert message is not None
    assert message["type"] == "message"
    assert message["data"] == audio_b64
    assert message["channel"] == channel

    await pubsub.unsubscribe()
    await pubsub.aclose()


async def test_publish_audio_suppresses_exceptions():
    mock_redis = AsyncMock()
    mock_redis.publish.side_effect = ConnectionError("Redis is down")

    async def mock_redis_context():
        yield mock_redis

    with patch("src.services.live.redis_context", side_effect=mock_redis_context):
        manager = LiveConnectionManager()
        # Should not raise.
        await manager.publish_audio(uuid4(), "some-audio-data")


@pytest.mark.parametrize("cancel_first", [True, False])
async def test_demo_cancel_and_dial_claim_respect_the_first_transition(
    create_call,
    db_session,
    fresh_session_db,
    monkeypatch,
    cancel_first,
):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()
    monkeypatch.setattr("src.services.call_state.kick_webhook_dispatch", AsyncMock())
    first, second = (
        (cancel_pending_call, claim_call_for_dialing) if cancel_first else (claim_call_for_dialing, cancel_pending_call)
    )
    async with db_context() as first_session:
        assert await first(first_session, call.id) is True
    async with db_context() as second_session:
        assert await second(second_session, call.id) is False
    async with db_context() as verification:
        status = (await verification.execute(select(Call.status).where(Call.id == call.id))).scalar_one()
    assert status == (CallStatusEnum.CANCELLED if cancel_first else CallStatusEnum.PROCESSING)


@pytest.mark.parametrize("status", list(CallStatusEnum))
async def test_pending_cancel_is_idempotent_and_never_cancels_claimed_or_terminal_calls(
    create_call,
    db_session,
    fresh_session_db,
    monkeypatch,
    status,
):
    call = await create_call(status=status)
    await db_session.commit()
    kick = AsyncMock()
    monkeypatch.setattr("src.services.call_state.kick_webhook_dispatch", kick)
    async with db_context() as session:
        assert await cancel_pending_call(session, call.id) is (
            status in (CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED)
        )
        assert await cancel_pending_call(session, call.id) is False
        assert await cancel_pending_call(session, uuid4()) is False
    async with db_context() as verification:
        persisted = (await verification.execute(select(Call).where(Call.id == call.id))).scalar_one()
        assert persisted.status == (
            CallStatusEnum.CANCELLED if status in (CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED) else status
        )
        assert persisted.end_call_reason is None
    assert kick.await_count == int(status in (CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED))


async def test_a_stalled_dashboard_socket_never_holds_the_manager_lock():
    manager = LiveConnectionManager()
    sending = asyncio.Event()

    async def stall(_message):
        sending.set()  # a bare sleep(0) below would not prove the send was ever reached
        await asyncio.sleep(3600)

    stalled = SimpleNamespace(send_json=AsyncMock(side_effect=stall), close=AsyncMock())
    manager.active_connections["ws-1"] = [stalled]

    delivery = asyncio.create_task(manager._deliver_to_local_connections("ws-1", {"type": "transcript"}))
    await asyncio.wait_for(sending.wait(), timeout=1)

    async with asyncio.timeout(1):
        await manager.add_whisper_listener(uuid4(), AsyncMock(), lambda: True, uuid4())

    delivery.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await delivery
