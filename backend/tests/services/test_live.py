import asyncio
import contextlib
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import update

from src.enums.live import LiveMessageTypeEnum
from src.enums.telephony import CallStatusEnum, EndCallReasonEnum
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
)
from src.services.live import LiveConnectionManager, hangup_demo_call, publish_workspace_event
from src.utils.time_utils import utcnow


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


async def test_hangup_demo_call_cancels_queued_call(create_call, db_session):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()

    await hangup_demo_call(call.id)

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_hangup_demo_call_terminates_processing_call(create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_demo_sid")
    await db_session.commit()

    terminate = AsyncMock(return_value=True)
    with patch("src.services.live.terminate_call_leg", new=terminate):
        await hangup_demo_call(call.id)

    terminate.assert_awaited_once()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.end_call_reason == EndCallReasonEnum.USER_HANGUP
    assert call.ended_at is not None


async def test_hangup_demo_call_marks_completed_when_termination_fails(create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_demo_sid")
    await db_session.commit()

    terminate = AsyncMock(return_value=False)
    with patch("src.services.live.terminate_call_leg", new=terminate):
        await hangup_demo_call(call.id)

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED


async def test_hangup_demo_call_missing_call_is_noop(db_session):
    # No exception, no state change — just returns.
    await hangup_demo_call(uuid4())


async def test_hangup_demo_call_records_real_duration_on_a_live_call(create_call, db_session):
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_demo_sid",
        duration=0,
        started_at=utcnow() - timedelta(seconds=165),
    )
    await db_session.commit()

    with patch("src.services.live.terminate_call_leg", new=AsyncMock(return_value=True)):
        await hangup_demo_call(call.id)

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.duration == pytest.approx(165, abs=2)


async def test_hangup_demo_call_does_not_stomp_a_call_the_finalizer_already_closed(create_call, db_session):
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_demo_sid",
        duration=0,
        started_at=utcnow() - timedelta(seconds=165),
    )
    await db_session.commit()

    finalized_at = utcnow()

    async def finalizer_wins_the_race(_call):
        async with db_context() as db:
            await db.execute(
                update(Call)
                .where(Call.id == call.id)
                .values(
                    status=CallStatusEnum.COMPLETED,
                    ended_at=finalized_at,
                    end_call_reason=EndCallReasonEnum.ASSISTANT_HANGUP,
                    duration=165,
                    cost_details={"usage": {}, "wallclock_seconds": 165.0},
                )
            )
            await db.commit()
        return True

    with patch("src.services.live.terminate_call_leg", new=finalizer_wins_the_race):
        await hangup_demo_call(call.id)

    await db_session.refresh(call)
    assert call.end_call_reason == EndCallReasonEnum.ASSISTANT_HANGUP
    assert call.duration == 165
    assert call.cost_details is not None


async def test_hangup_demo_call_keeps_duration_zero_when_call_never_connected(create_call, db_session):
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_demo_sid",
        duration=0,
        started_at=None,
    )
    await db_session.commit()

    with patch("src.services.live.terminate_call_leg", new=AsyncMock(return_value=True)):
        await hangup_demo_call(call.id)

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.duration == 0


async def test_a_stalled_dashboard_socket_never_holds_the_manager_lock():
    manager = LiveConnectionManager()
    stalled = SimpleNamespace(send_json=AsyncMock(side_effect=lambda _m: asyncio.sleep(3600)), close=AsyncMock())
    manager.active_connections["ws-1"] = [stalled]

    delivery = asyncio.create_task(manager._deliver_to_local_connections("ws-1", {"type": "transcript"}))
    await asyncio.sleep(0)

    async with asyncio.timeout(1):
        await manager.add_whisper_listener(uuid4(), lambda _t: None)

    delivery.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await delivery
