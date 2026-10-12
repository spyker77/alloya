from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from src.api.live import _send_processing_calls_from_db
from src.config import CONFIG
from src.enums.telephony import CallDirectionEnum, CallSessionStatusEnum, CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.infrastructure.db import db_context
from src.main import app
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.message import Message
from src.schemas.call import AssistantConfigSnapshot
from src.services import call as call_service
from src.services import call_session as call_session_service
from src.services.api_key import APIKeyService
from src.services.call_state import claim_call_for_dialing
from src.services.demo import (
    DEMO_CALLS_PER_NUMBER_PER_DAY,
    DemoAssistantInfo,
    demo_quota_exceeded,
    get_demo_context_addendum,
)


async def test_get_live_calls(
    test_client,
    auth_headers,
    test_user,
    create_call,
    create_call_session,
    create_message,
    mock_websocket,
    db_session,
):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await create_call_session(call.id, call.phone_number_id, call.workspace_id)
    revision = datetime(2026, 9, 12, 10, 0, 1, 200, tzinfo=UTC)
    await create_message(call.id, content="Исправленный ответ", sequence=4, updated_at=revision)
    await create_message(
        call.id,
        speaker=SpeakerEnum.SYSTEM,
        kind=MessageKindEnum.INTERNAL,
        content="private vendor data",
        sequence=5,
    )
    await db_session.commit()

    response = await test_client.get("/calls/live", headers=auth_headers)

    assert response.status_code == 200
    snapshot = next(row for row in response.json() if row["call_id"] == str(call.id))
    assert snapshot["messages"][0]["sequence"] == 4
    assert snapshot["messages"][0]["message"] == "Исправленный ответ"
    assert datetime.fromisoformat(snapshot["messages"][0]["updated_at"]) == revision
    assert [row["sequence"] for row in snapshot["messages"]] == [4]
    assert "private vendor data" not in response.text
    await _send_processing_calls_from_db(mock_websocket, test_user.workspace_id)
    frame = next(
        args[0] for args, _kwargs in mock_websocket.send_json.call_args_list if args[0]["call_id"] == str(call.id)
    )
    assert [row["sequence"] for row in frame["data"]["messages"]] == [4]


async def test_live_snapshots_exclude_terminal_and_abandoned_calls(
    test_client,
    auth_headers,
    test_user,
    create_test_user,
    create_call,
    create_call_session,
    mock_websocket,
    db_session,
    monkeypatch,
):
    now = call_session_service.utcnow()
    cutoff = now - timedelta(seconds=call_session_service.STALE_THRESHOLD_SECONDS)
    monkeypatch.setattr(call_session_service, "utcnow", lambda: now)
    expected = set()
    for call_status in CallStatusEnum:
        for session_status in CallSessionStatusEnum:
            call = await create_call(status=call_status)
            await create_call_session(
                call.id, call.phone_number_id, call.workspace_id, status=session_status, last_heartbeat_at=cutoff
            )
            if call_status == CallStatusEnum.PROCESSING and session_status in (
                CallSessionStatusEnum.CONNECTING,
                CallSessionStatusEnum.ACTIVE,
            ):
                expected.add(str(call.id))

    for call_ended, session_ended, heartbeat in (
        (None, None, cutoff - timedelta(microseconds=1)),
        (now, None, now),
        (None, now, now),
    ):
        call = await create_call(status=CallStatusEnum.PROCESSING, ended_at=call_ended)
        await create_call_session(
            call.id,
            call.phone_number_id,
            call.workspace_id,
            ended_at=session_ended,
            last_heartbeat_at=heartbeat,
        )
    await create_call(status=CallStatusEnum.PROCESSING)
    other_user = await create_test_user()
    for workspace_id in (other_user.workspace_id, test_user.workspace_id):
        call = await create_call(status=CallStatusEnum.PROCESSING, owner=other_user)
        await create_call_session(call.id, call.phone_number_id, workspace_id)
    await db_session.commit()

    statement = (
        select(Call.id, Call.status, Call.ended_at, CallSession.status, CallSession.last_heartbeat_at)
        .join(CallSession)
        .order_by(Call.id)
    )
    before = (await db_session.execute(statement)).all()
    response = await test_client.get("/calls/live", headers=auth_headers)
    assert response.status_code == 200
    await _send_processing_calls_from_db(mock_websocket, test_user.workspace_id)
    frames = [args[0] for args, _kwargs in mock_websocket.send_json.call_args_list]
    assert {
        "rest": {row["call_id"] for row in response.json()},
        "websocket": {frame["call_id"] for frame in frames},
    } == {"rest": expected, "websocket": expected}
    assert all(frame["data"]["status"] == CallStatusEnum.PROCESSING.value for frame in frames)
    assert (await db_session.execute(statement)).all() == before


async def test_call_responses_keep_customer_history_but_not_platform_instructions(
    test_client,
    auth_headers,
    create_call,
    assistant_config_factory,
    db_session,
):
    config = assistant_config_factory(
        system_prompt="PRIVATE_PLATFORM_INSTRUCTIONS", raw_system_prompt="# Инструкции\n\n- Уточняйте номер заявки"
    ).model_dump(mode="json")
    previous = {**config, "raw_system_prompt": "# Инструкции до передачи\n\n- Применённое правило обучения"}
    call = await create_call(
        status=CallStatusEnum.SCHEDULED,
        assistant_config=config,
        assistant_config_history=[{"config": previous}, {"config": config}],
    )
    await db_session.commit()

    for method, path in (("GET", f"/calls/{call.id}"), ("POST", f"/calls/{call.id}/cancel")):
        response = await test_client.request(method, path, headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert "PRIVATE_PLATFORM_INSTRUCTIONS" not in response.text
        snapshots = [data["assistant_config"], *(segment["config"] for segment in data["assistant_config_history"])]
        assert [snapshot["raw_system_prompt"] for snapshot in snapshots] == [
            config["raw_system_prompt"],
            previous["raw_system_prompt"],
            config["raw_system_prompt"],
        ]
        assert all("system_prompt" not in snapshot for snapshot in snapshots)

    await db_session.refresh(call)
    assert call.assistant_config == config
    assert [segment["config"] for segment in call.assistant_config_history] == [previous, config]


async def test_list_calls(test_client, auth_headers, test_call, db_session):
    await db_session.commit()

    response = await test_client.get("/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert "total" in data
    assert "page" in data
    assert "page_size" in data
    assert isinstance(data["items"], list)
    assert len(data["items"]) >= 1
    call = data["items"][0]
    assert "id" in call
    assert "direction" in call
    assert "called_number" in call
    assert "outgoing_number" in call
    assert "status" in call


async def test_list_calls_pagination(test_client, auth_headers, create_call, db_session):
    for _ in range(5):
        await create_call()
    await db_session.commit()

    response = await test_client.get("/calls?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] >= 5
    assert data["page"] == 1
    assert data["page_size"] == 2


@pytest.mark.parametrize(
    "seed_kwargs,query_string,expected_total,item_assertion_field,item_assertion_matcher",
    [
        (
            [
                {"called_number": "+70001111111"},
                {"called_number": "+70002222222"},
                {"called_number": "+70001111333"},
            ],
            "search=1111",
            2,
            "called_number",
            lambda value: "1111" in value,
        ),
        (
            [{"status": "completed"}, {"status": "error"}, {"status": "completed"}],
            "status=completed",
            2,
            "status",
            lambda value: value == "completed",
        ),
        (
            [{"direction": "outgoing"}, {"direction": "incoming"}, {"direction": "outgoing"}],
            "direction=incoming",
            1,
            "direction",
            lambda value: value == "incoming",
        ),
        (
            [{"sentiment": "positive"}, {"sentiment": "negative"}, {"sentiment": "negative"}],
            "sentiment=negative",
            2,
            "sentiment",
            lambda value: value == "negative",
        ),
    ],
    ids=["search_by_called_number", "filter_by_status", "filter_by_direction", "filter_by_sentiment"],
)
async def test_list_calls_filters(
    test_client,
    auth_headers,
    create_call,
    db_session,
    seed_kwargs,
    query_string,
    expected_total,
    item_assertion_field,
    item_assertion_matcher,
):
    for kwargs in seed_kwargs:
        await create_call(**kwargs)
    await db_session.commit()

    response = await test_client.get(f"/calls?{query_string}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == expected_total
    assert all(item_assertion_matcher(item[item_assertion_field]) for item in data["items"])


async def test_list_calls_invalid_status(test_client, auth_headers):
    response = await test_client.get("/calls?status=invalid", headers=auth_headers)

    assert response.status_code == 422


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/calls/live"),
        ("GET", "/calls"),
        ("GET", "/calls/{id}"),
        ("GET", "/calls/{id}/status"),
        ("GET", "/calls/{id}/recording"),
        ("POST", "/calls/dial"),
        ("GET", "/calls/queue"),
        ("POST", "/calls/{id}/hangup"),
        ("POST", "/calls/test"),
    ],
    ids=["live", "list", "get", "status", "recording", "dial", "queue", "hangup", "test-call"],
)
async def test_unauthenticated(test_client, test_call, method, path):
    url = path.format(id=test_call.id)
    kwargs = {}
    if method == "POST":
        kwargs["json"] = {"called_number": "+70001234567", "assistant_id": str(uuid4())}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 401


async def test_get_single_call(test_client, auth_headers, test_call, db_session):
    await db_session.commit()

    response = await test_client.get(f"/calls/{test_call.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(test_call.id)
    assert data["direction"] == CallDirectionEnum.OUTGOING.value
    assert data["called_number"] == test_call.called_number


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/calls/{id}"),
        ("GET", "/calls/{id}/status"),
        ("GET", "/calls/{id}/recording"),
        ("POST", "/calls/{id}/hangup"),
        ("POST", "/calls/{id}/cancel"),
    ],
    ids=["get", "status", "recording", "hangup", "cancel"],
)
async def test_not_found(test_client, auth_headers, method, path):
    url = path.format(id=uuid4())
    kwargs = {"headers": auth_headers}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


async def test_get_single_call_wrong_user(test_client, create_test_user, create_call, db_session, auth_headers_for):
    other_user = await create_test_user()
    call = await create_call(owner=other_user)
    await db_session.commit()

    another_user = await create_test_user()
    headers = auth_headers_for(another_user)

    response = await test_client.get(f"/calls/{call.id}", headers=headers)

    assert response.status_code == 404


async def test_get_call_latency_is_the_felt_wait_not_model_speed(test_client, auth_headers, create_call, db_session):
    call = await create_call(
        cost_details={
            "price_total_usd": 0.01,
            "turn_latency": {
                "turn_count": 4,
                "inference": {
                    "min": 280.0,
                    "max": 800.0,
                    "mean": 450.0,
                    "median": 400.0,
                    "values_ms": [280.0, 380.0, 420.0, 800.0],
                },
                "felt": {"min": 760.0, "max": 1500.0, "mean": 1130.0, "median": 1130.0, "values_ms": [760.0, 1500.0]},
            },
        }
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    latency = response.json()["latency"]
    assert latency is not None
    assert latency["median_ms"] == 1130.0
    assert latency["avg_ms"] == 1130.0
    assert latency["min_ms"] == 760.0
    assert latency["max_ms"] == 1500.0
    assert latency["turn_count"] == 2


async def test_a_call_with_only_model_speed_stats_shows_no_latency(test_client, auth_headers, create_call, db_session):
    call = await create_call(
        cost_details={
            "price_total_usd": 0.01,
            "turn_latency": {
                "turn_count": 2,
                "inference": {"min": 280.0, "max": 800.0, "mean": 540.0, "median": 540.0, "values_ms": [280.0, 800.0]},
            },
        }
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["latency"] is None


async def test_get_call_exposes_the_transfer_handover_offset(test_client, auth_headers, create_call, db_session):
    call = await create_call(
        recording_duration=60.0,
        cost_details={"transfer_leg": {"to": "+70005556677", "seconds": 42, "at_ms": 29500}},
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["transfer"] == {"at_ms": 29500, "operator_seconds": 42}


async def test_transfer_offset_is_dropped_when_the_recording_never_landed(
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    call = await create_call(
        recording_duration=None,
        cost_details={"transfer_leg": {"to": "+70005556677", "seconds": 42, "at_ms": 29500}},
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["transfer"] == {"at_ms": None, "operator_seconds": 42}


async def test_transfer_offset_is_dropped_when_it_falls_outside_the_recording(
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    call = await create_call(
        recording_duration=10.0,
        cost_details={"transfer_leg": {"to": "+70005556677", "seconds": 42, "at_ms": 29500}},
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["transfer"] == {"at_ms": None, "operator_seconds": 42}


async def test_get_call_transfer_offset_is_null_for_a_leg_recorded_before_offsets_existed(
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    call = await create_call(
        recording_duration=60.0,
        cost_details={"transfer_leg": {"to": "+70005556677", "seconds": 42}},
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["transfer"] == {"at_ms": None, "operator_seconds": 42}


async def test_get_call_without_a_transfer_reports_none(test_client, auth_headers, create_call, db_session):
    call = await create_call()
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["transfer"] is None


async def test_get_call_without_latency(test_client, auth_headers, create_call, db_session):
    call = await create_call()
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["latency"] is None


async def test_get_call_latency_zero_turns(test_client, auth_headers, create_call, db_session):
    call = await create_call(
        cost_details={
            "price_total_usd": 0.0,
            "turn_latency": {
                "turn_count": 0,
                "inference": {"min": 0.0, "max": 0.0, "mean": 0.0, "median": 0.0, "values_ms": []},
            },
        }
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["latency"] is None


async def test_a_july_era_blob_without_felt_shows_no_latency(test_client, auth_headers, create_call, db_session):
    call = await create_call(
        cost_details={
            "turn_latency": {
                "turn_count": 2,
                "pipeline": {"min": 300.0, "max": 500.0, "mean": 400.0, "median": 400.0, "values_ms": [300.0, 500.0]},
                "inference": {"min": 250.0, "max": 450.0, "mean": 350.0, "median": 350.0, "values_ms": [250.0, 450.0]},
                "vad": {"min": 40.0, "max": 50.0, "mean": 45.0, "median": 45.0, "values_ms": [40.0, 50.0]},
            },
        }
    )
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["latency"] is None


async def test_list_calls_is_lean(test_client, auth_headers, create_call, db_session):
    await create_call()
    await db_session.commit()

    items = (await test_client.get("/calls", headers=auth_headers)).json()["items"]
    assert len(items) >= 1
    item = items[0]
    assert "assistant_name" in item
    for heavy in ("messages", "assistant_config", "assistant_config_history", "latency"):
        assert heavy not in item


async def test_call_details_preserve_safe_recorded_actions_without_exposing_private_evidence(
    test_client,
    auth_headers,
    create_call,
    create_message,
    assistant_config_factory,
    db_session,
):
    config = assistant_config_factory(name="Продажи", system_prompt="private prompt").model_dump(mode="json")
    call = await create_call(assistant_config=config)
    plain = await create_call()
    receipt = {
        "assistant_id": None,
        "assistant_name": "Продажи до передачи",
        "tool_name": "crm_create_booking",
        "outcome": "accepted",
        "summary": "Запрос принят",
    }
    for sequence, kind, outcome in (
        (2, MessageKindEnum.INTERNAL, "unknown"),
        (4, MessageKindEnum.ACTION, "accepted"),
        (7, MessageKindEnum.ACTION, "unknown"),
        (9, MessageKindEnum.ACTION, "confirmed"),
    ):
        await create_message(
            call.id,
            sequence=sequence,
            speaker=SpeakerEnum.SYSTEM,
            kind=kind,
            content="private provider result",
            action_outcome={**receipt, "outcome": outcome, "legacy_ref": "private provider result"},
        )
    await create_message(
        call.id,
        sequence=6,
        speaker=SpeakerEnum.SYSTEM,
        kind=MessageKindEnum.ACTION,
        action_outcome={**receipt, "summary": "x" * 501},
    )
    await db_session.commit()
    response = await test_client.get("/calls", headers=auth_headers)
    assert response.status_code == 200
    assert {item["id"] for item in response.json()["items"]} == {str(call.id), str(plain.id)}
    assert "private" not in response.text
    persisted = (
        select(Message.sequence, Message.content, Message.action_outcome)
        .where(Message.call_id == call.id)
        .order_by(Message.sequence)
    )
    before = (await db_session.execute(persisted)).all()
    for endpoint in (f"/calls/{call.id}", f"/calls/{call.id}/status"):
        detail = await test_client.get(endpoint, headers=auth_headers)
        assert detail.status_code == 200
        messages = detail.json()["messages"]
        assert [message["sequence"] for message in messages] == [4, 6, 7, 9]
        assert messages[0]["action_outcome"] == receipt
        assert messages[1]["action_outcome"] is None
        assert messages[2]["action_outcome"] == {**receipt, "outcome": "unknown"}
        assert messages[3]["action_outcome"] == {**receipt, "outcome": "confirmed"}
        assert "private" not in detail.text
    assert (await db_session.execute(persisted)).all() == before
    await create_message(
        call.id,
        sequence=11,
        speaker=SpeakerEnum.SYSTEM,
        kind=MessageKindEnum.INTERNAL,
        content="секретныйкрокодил",
    )
    await db_session.commit()
    hidden = await test_client.get("/calls?search=секретныйкрокодил", headers=auth_headers)
    assert hidden.status_code == 200
    assert hidden.json()["total"] == 0
    assert "секретныйкрокодил" not in hidden.text


async def test_get_call_status(test_client, auth_headers, test_call, db_session):
    await db_session.commit()

    response = await test_client.get(f"/calls/{test_call.id}/status", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(test_call.id)
    assert data["status"] == CallStatusEnum.COMPLETED.value
    assert data["direction"] == CallDirectionEnum.OUTGOING.value
    assert data["called_number"] == test_call.called_number


async def test_get_call_recording_success(test_client, auth_headers, test_call):
    response = await test_client.get(f"/calls/{test_call.id}/recording", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "url" in data
    assert test_call.recording_key in data["url"]


async def test_get_call_recording_no_recording(test_client, auth_headers, create_call, db_session):
    call = await create_call()
    call.recording_key = None
    await db_session.commit()

    response = await test_client.get(f"/calls/{call.id}/recording", headers=auth_headers)

    assert response.status_code == 404
    assert "нет записи" in response.json()["error"]["message"].lower()


async def test_get_recording_file_missing_from_storage(test_client, auth_headers, create_call, db_session):
    call = await create_call()
    call.recording_key = "recordings/missing_file.mp3"
    await db_session.commit()

    with patch("src.api.calls.get_file_url", return_value=None):
        response = await test_client.get(f"/calls/{call.id}/recording", headers=auth_headers)

    assert response.status_code == 404
    assert "не найден в хранилище" in response.json()["error"]["message"].lower()


async def test_dial_success_with_slot_acquisition(
    test_client,
    auth_headers,
    create_assistant,
    create_phone_number,
    db_session,
):
    assistant = await create_assistant()
    phone = await create_phone_number()
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/dial",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert "call_id" in data
        assert data["status"] == "queued"

        mock_task.kiq.assert_called_once()

    result = await db_session.execute(
        select(CallSession).where(
            CallSession.phone_number_id == phone.id,
            CallSession.status == CallSessionStatusEnum.CONNECTING,
        )
    )
    sessions = list(result.scalars().all())
    assert len(sessions) == 1


async def test_dial_retry_returns_persisted_status_without_enqueueing_again(
    test_client,
    auth_headers,
    test_user,
    test_assistant,
    create_phone_number,
    db_session,
):
    await create_phone_number()
    request = {
        "called_number": "+70001234567",
        "assistant_id": str(test_assistant.id),
        "client_reference": "external:order-42",
    }
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        placed = await test_client.post("/calls/dial", headers=auth_headers, json=request)
        assert placed.status_code == 200
        call = await db_session.get_one(Call, UUID(placed.json()["call_id"]))
        call.status = CallStatusEnum.COMPLETED
        await db_session.commit()
        replay = await test_client.post("/calls/dial", headers=auth_headers, json=request)
        assert replay.status_code == 200
        assert replay.json()["call_id"] == str(call.id)
        assert replay.json()["status"] == "completed"
        assert "поставлен в очередь" not in replay.json()["message"]
        task.kiq.assert_awaited_once_with(str(call.id))


async def test_dial_no_phone_numbers(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/dial",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert "нет подключённых номеров" in response.json()["error"]["message"].lower()


async def test_dial_assistant_not_found(test_client, auth_headers, create_phone_number, db_session):
    await create_phone_number()
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/dial",
            json={"called_number": "+70001234567", "assistant_id": str(uuid4())},
            headers=auth_headers,
        )

        assert response.status_code == 404
        assert "не найден" in response.json()["error"]["message"].lower()


async def test_dial_queue_failure_returns_error(
    test_client,
    auth_headers,
    create_assistant,
    create_phone_number,
    db_session,
):
    assistant = await create_assistant()
    await create_phone_number()
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock(side_effect=Exception("Queue error"))

        response = await test_client.post(
            "/calls/dial",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 500


async def test_get_queue_status(test_client, auth_headers):
    response = await test_client.get("/calls/queue", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "queued" in data
    assert "processing" in data
    assert isinstance(data["queued"], int)
    assert isinstance(data["processing"], int)


async def test_hangup_call_success(test_client, auth_headers, create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call.call_sid = "CAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    await db_session.commit()

    with patch("src.services.call.terminate_call_leg", new=AsyncMock(return_value=True)):
        response = await test_client.post(f"/calls/{call.id}/hangup", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert data["call_sid"] == call.call_sid
    assert data["provider_terminated"] is True

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.ended_at is not None
    assert call.end_call_reason is not None


async def test_hangup_call_provider_fails_but_db_updates(test_client, auth_headers, create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call.call_sid = "CAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    await db_session.commit()

    with patch("src.services.call.terminate_call_leg", new=AsyncMock(return_value=False)):
        response = await test_client.post(f"/calls/{call.id}/hangup", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert data["provider_terminated"] is False

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.ended_at is not None


async def test_hangup_call_not_in_progress(test_client, auth_headers, create_call, db_session):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    call.call_sid = "CAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    await db_session.commit()

    response = await test_client.post(f"/calls/{call.id}/hangup", headers=auth_headers)

    assert response.status_code == 400
    assert "не в процессе" in response.json()["error"]["message"].lower()


async def test_hangup_call_no_call_sid(test_client, auth_headers, create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call.call_sid = None
    await db_session.commit()

    response = await test_client.post(f"/calls/{call.id}/hangup", headers=auth_headers)

    assert response.status_code == 400
    assert response.json()["error"]["message"] == "Идентификатор звонка недоступен для завершения"


async def test_hangup_call_wrong_workspace(test_client, create_test_user, create_call, db_session, auth_headers_for):
    other_user = await create_test_user()
    call = await create_call(owner=other_user, status=CallStatusEnum.PROCESSING)
    call.call_sid = "CAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    await db_session.commit()

    another_user = await create_test_user()
    headers = auth_headers_for(another_user)

    response = await test_client.post(f"/calls/{call.id}/hangup", headers=headers)

    assert response.status_code == 404


@pytest.mark.parametrize("initial_status", [CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED])
async def test_cancel_call_success(test_client, auth_headers, create_call, db_session, initial_status):
    call = await create_call(status=initial_status)
    await db_session.commit()

    response = await test_client.post(f"/calls/{call.id}/cancel", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(call.id)
    assert data["status"] == CallStatusEnum.CANCELLED.value

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_cancel_call_losing_to_dial_claim_returns_conflict_without_false_cancellation(
    test_client,
    auth_headers,
    create_call,
    db_session,
    fresh_session_db,
    monkeypatch,
):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()
    original_cancel = call_service.CallService.cancel_call

    async def claim_after_route_precheck(service, pending):
        assert pending.status == CallStatusEnum.QUEUED
        async with db_context() as claimant:
            assert await claim_call_for_dialing(claimant, pending.id)
        return await original_cancel(service, pending)

    monkeypatch.setattr(call_service.CallService, "cancel_call", claim_after_route_precheck)
    response = await test_client.post(f"/calls/{call.id}/cancel", headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "Статус звонка изменился. Обновите страницу"
    async with db_context() as verification:
        persisted = (await verification.execute(select(Call).where(Call.id == call.id))).scalar_one()
        assert persisted.status == CallStatusEnum.PROCESSING
        assert persisted.end_call_reason is None


async def test_cancel_call_not_cancellable(test_client, auth_headers, create_call, db_session):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.commit()

    response = await test_client.post(f"/calls/{call.id}/cancel", headers=auth_headers)

    assert response.status_code == 400
    assert response.json()["error"]["message"] == (
        "Звонок в текущем статусе нельзя отменить. Отменить можно только запланированный или ожидающий звонок"
    )


async def test_test_call_success(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert "call_id" in data
        assert data["status"] == "queued"
        assert "тестовый звонок" in data["message"].lower()

        mock_task.kiq.assert_called_once()


async def test_test_call_not_configured(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = ""

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 503
        assert "не настро" in response.json()["error"]["message"].lower()


async def test_test_call_assistant_not_found(test_client, auth_headers):
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(uuid4())},
            headers=auth_headers,
        )

        assert response.status_code == 404
        assert "не найден" in response.json()["error"]["message"].lower()


async def test_test_call_blocked_when_billing_inactive(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.api.calls.can_workspace_make_calls", AsyncMock(return_value=(False, "No active subscription."))),
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

    assert response.status_code == 402


async def test_test_call_rejected_for_api_key(test_client, db_session, redis_client, test_user, create_assistant):
    api_key_service = APIKeyService(db_session, redis_client)
    assistant = await create_assistant()
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Test Key",
        created_by_user_id=test_user.user.id,
    )
    await db_session.commit()

    headers = {"X-API-Key": plain_key}

    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=headers,
        )

        assert response.status_code == 403
        assert "недоступен через api-ключ" in response.json()["error"]["message"].lower()


async def test_test_call_no_phone_number_id_on_call(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 200

    call_id = UUID(response.json()["call_id"])
    result = await db_session.execute(select(Call).where(Call.id == call_id))
    call = result.scalar_one()
    assert call.phone_number_id is None
    assert call.outgoing_number == "+70007654321"


async def test_test_call_gets_an_owner_trackable_slot(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 200

    call_id = UUID(response.json()["call_id"])
    result = await db_session.execute(select(CallSession).where(CallSession.call_id == call_id))
    sessions = list(result.scalars().all())
    assert len(sessions) == 1
    assert sessions[0].phone_number_id is None


async def test_regular_dial_unchanged_requires_phone(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/dial",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert "нет подключённых номеров" in response.json()["error"]["message"].lower()


async def test_dial_blocks_foreign_destination(
    test_client,
    auth_headers,
    create_assistant,
    create_phone_number,
    db_session,
):
    assistant = await create_assistant()
    await create_phone_number()
    await db_session.commit()

    response = await test_client.post(
        "/calls/dial",
        json={"called_number": "+12025550123", "assistant_id": str(assistant.id)},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "+7" in response.json()["error"]["message"]


async def test_dial_blocks_premium_destination(
    test_client,
    auth_headers,
    create_assistant,
    create_phone_number,
    db_session,
):
    assistant = await create_assistant()
    await create_phone_number()
    await db_session.commit()

    response = await test_client.post(
        "/calls/dial",
        json={"called_number": "+78091234567", "assistant_id": str(assistant.id)},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "не поддерживаются" in response.json()["error"]["message"].lower()


async def test_demo_call_success(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000001"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "queued"
    mock_task.kiq.assert_awaited_once()


async def test_demo_call_rejected_without_internal_key(test_client):
    response = await test_client.post("/calls/demo", json={"phone_number": "+70001234568"})

    assert response.status_code == 403
    assert "внутренний" in response.json()["error"]["message"].lower()


async def test_demo_call_rejected_with_wrong_key(test_client):
    response = await test_client.post(
        "/calls/demo",
        json={"phone_number": "+70001234568"},
        headers={"X-Internal-Key": "wrong-key"},
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "platform_caller_id,demo_info,expected_detail",
    [
        ("", None, "не настро"),
        ("+70001234567", None, "не настро"),
    ],
    ids=["no-platform-caller-id", "no-demo-assistant"],
)
async def test_demo_call_misconfigured(test_client, platform_caller_id, demo_info, expected_detail):
    app.state.demo_assistant = demo_info
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = platform_caller_id

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000002"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 503
    assert expected_detail in response.json()["error"]["message"].lower()


async def test_demo_call_assistant_not_found(test_client):
    app.state.demo_assistant = DemoAssistantInfo(assistant_id=uuid4(), workspace_id=uuid4())
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000003"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 503
    assert "не найден" in response.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "payload",
    [
        {"phone_number": "aaaaaaaaaa"},
        {"phone_number": "+" + "1" * 25},
    ],
    ids=["invalid-e164", "phone-too-long"],
)
async def test_demo_call_validation_422(test_client, payload):
    response = await test_client.post("/calls/demo", json=payload, headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY})
    assert response.status_code == 422


async def test_demo_call_context_survives_queued_snapshot_and_media_preparation(
    test_client,
    test_assistant,
    db_session,
):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000004", "context": "beauty"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200

    queued = await db_session.get(Call, mock_task.kiq.call_args[0][0])
    snapshot = AssistantConfigSnapshot.model_validate(queued.assistant_config)
    addendum = get_demo_context_addendum("beauty")
    assert addendum is not None
    assert snapshot.raw_system_prompt == f"{test_assistant.system_prompt}\n\n{addendum}"
    prepared = await call_service.CallService(db_session).prepare_assistant_config(snapshot)
    assert prepared.system_prompt.count(addendum) == 1
    assert prepared.assistant_id == test_assistant.id
    assert prepared.workspace_id == test_assistant.workspace_id
    assert test_assistant.system_prompt not in ("", snapshot.raw_system_prompt)


async def test_demo_call_with_unknown_context_succeeds(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000005", "context": "unknown-vertical"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


async def test_demo_call_with_locale_overrides_language(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000006", "locale": "en"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200


async def test_demo_call_with_invalid_locale_succeeds(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70000000007", "locale": "xx"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


async def test_demo_call_with_context_and_locale(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/calls/demo",
            json={
                "phone_number": "+70000000008",
                "context": "hotels",
                "locale": "en",
            },
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


@pytest.mark.parametrize(
    "phone,expected_fragment",
    [
        ("+972541234567", "только для номеров с кодами"),
        ("+491701234567", "только для номеров с кодами"),
        ("+14155551234", "только для номеров с кодами"),
        ("+447400123456", "только для номеров с кодами"),
        ("+881623432333", "только для номеров с кодами"),
        ("+88224001234", "только для номеров с кодами"),
        ("+380441234567", "только для номеров с кодами"),
    ],
    ids=["israel", "germany", "usa", "uk", "iridium", "intl-networks", "ukraine"],
)
async def test_demo_call_blocks_non_ru_country(test_client, test_assistant, phone, expected_fragment):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": phone},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 400
    assert expected_fragment in response.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "phone",
    ["+78031234567", "+78041234567", "+78091234567"],
    ids=["803-paid-info", "804-intl-cards", "809-paid-info"],
)
async def test_demo_call_blocks_ru_premium_prefixes(test_client, test_assistant, phone):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": phone},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 400
    assert "не поддерживается" in response.json()["error"]["message"].lower()


async def test_demo_call_allows_ru_mobile(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70001234567"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 200
    assert response.json()["status"] == "queued"


async def test_demo_call_allows_belarus(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+375001234567"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 200


async def test_demo_call_allows_ru_toll_free_800(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock()
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+78001234567"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 200


async def test_demo_call_bot_trap_silently_drops_before_destination_check(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+70001234567", "fax_number": "i-am-a-bot"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 503


async def test_demo_call_bot_trap_silently_drops_for_blocked_country(test_client, test_assistant):
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    with patch("src.api.calls.CONFIG") as mock_config:
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        response = await test_client.post(
            "/calls/demo",
            json={"phone_number": "+972541234567", "fax_number": "x"},
            headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
        )
    assert response.status_code == 503


async def test_test_call_queue_failure_returns_error(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.commit()

    with (
        patch("src.api.calls.CONFIG") as mock_config,
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_config.PLATFORM_CALLER_ID = "+70007654321"
        mock_task.kiq = AsyncMock(side_effect=Exception("Queue error"))

        response = await test_client.post(
            "/calls/test",
            json={"called_number": "+70001234567", "assistant_id": str(assistant.id)},
            headers=auth_headers,
        )

        assert response.status_code == 500


async def test_list_calls_search_returns_match_over_http(test_client, auth_headers, create_call, db_session):
    await create_call(summary="Клиент запросил возврат предоплаты")
    await create_call(summary="Другая тема")
    await db_session.commit()

    response = await test_client.get("/calls?search=возврат", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    match = body["items"][0]["match"]
    assert match["field"] == "summary"
    assert "<em>" in match["snippet"]
    browse = (await test_client.get("/calls", headers=auth_headers)).json()
    assert all(item["match"] is None for item in browse["items"])


@pytest.mark.cold_database
async def test_search_past_its_deadline_is_not_a_status_the_client_retries(
    test_client,
    auth_headers,
    create_call,
    db_session,
    monkeypatch,
):
    await create_call(summary="Клиент запросил возврат предоплаты")
    await db_session.commit()
    monkeypatch.setattr(call_service, "CALL_SEARCH_TIMEOUT_SECONDS", 0.001)

    response = await test_client.get("/calls?search=возврат", headers=auth_headers)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "search_too_expensive"
    assert (
        response.json()["error"]["message"]
        == "Поиск занял слишком много времени. Уточните запрос и попробуйте ещё раз."
    )


async def test_a_cancel_that_is_not_our_deadline_is_not_blamed_on_the_search(
    test_client,
    auth_headers,
    create_call,
    db_session,
    monkeypatch,
):
    await create_call(summary="Клиент запросил возврат предоплаты")
    await db_session.commit()

    class ForeignCancel:
        sqlstate = call_service.QUERY_CANCELED_SQLSTATE

    async def cancelled_immediately(*args, **kwargs):
        raise DBAPIError("SELECT 1", {}, ForeignCancel())

    monkeypatch.setattr(call_service.CallService, "_search_calls", cancelled_immediately)

    with pytest.raises(DBAPIError):
        await test_client.get("/calls?search=возврат", headers=auth_headers)


async def test_the_cursor_returns_only_what_changed_since(test_client, auth_headers, create_call, db_session):
    older = await create_call()
    newer = await create_call()
    await db_session.commit()
    await db_session.execute(
        text("UPDATE calls SET updated_at = :t WHERE id = :i"),
        {"t": datetime(2026, 1, 1, tzinfo=UTC), "i": older.id},
    )
    await db_session.execute(
        text("UPDATE calls SET updated_at = :t WHERE id = :i"),
        {"t": datetime(2026, 6, 1, tzinfo=UTC), "i": newer.id},
    )
    await db_session.commit()
    db_session.expire_all()

    r = await test_client.get("/calls", params={"updated_after": "2026-03-01T00:00:00Z"}, headers=auth_headers)

    assert r.status_code == 200
    assert [i["id"] for i in r.json()["items"]] == [str(newer.id)]


async def test_a_tie_group_pages_without_skipping_or_repeating(test_client, auth_headers, create_call, db_session):
    calls = [await create_call() for _ in range(5)]
    await db_session.commit()
    await db_session.execute(
        text("UPDATE calls SET updated_at = :t WHERE id = ANY(:ids)"),
        {"t": datetime(2026, 5, 1, tzinfo=UTC), "ids": [c.id for c in calls]},
    )
    await db_session.commit()
    db_session.expire_all()

    seen: list[str] = []
    cursor = {"updated_after": "2026-01-01T00:00:00Z"}
    for _ in range(6):
        r = await test_client.get("/calls", params={**cursor, "page_size": 2}, headers=auth_headers)
        items = r.json()["items"]
        if not items:
            break
        seen.extend(i["id"] for i in items)
        cursor = {"updated_after": items[-1]["updated_at"], "updated_after_id": items[-1]["id"]}

    assert len(seen) == len(set(seen))
    assert set(seen) == {str(c.id) for c in calls}


async def test_the_cursor_advances_past_a_row_it_already_returned(test_client, auth_headers, create_call, db_session):
    call = await create_call()
    await db_session.commit()
    await db_session.execute(
        text("UPDATE calls SET updated_at = :t WHERE id = :i"),
        {"t": datetime(2026, 5, 1, tzinfo=UTC), "i": call.id},
    )
    await db_session.commit()
    db_session.expire_all()

    first = (
        await test_client.get(
            "/calls",
            params={"updated_after": "2026-01-01T00:00:00Z"},
            headers=auth_headers,
        )
    ).json()
    item = first["items"][0]
    again = await test_client.get(
        "/calls",
        params={"updated_after": item["updated_at"], "updated_after_id": item["id"]},
        headers=auth_headers,
    )

    assert again.json()["items"] == []


async def test_search_and_the_cursor_are_refused_together(test_client, auth_headers):
    r = await test_client.get(
        "/calls",
        params={"updated_after": "2026-01-01T00:00:00Z", "search": "привет"},
        headers=auth_headers,
    )

    assert r.status_code == 400


async def test_the_list_carries_the_outcome_a_integrator_needs(test_client, auth_headers, create_call):
    await create_call()

    item = (await test_client.get("/calls", headers=auth_headers)).json()["items"][0]

    for field in ("updated_at", "end_call_reason", "outcome", "outcome_summary", "client_reference", "campaign_id"):
        assert field in item


async def test_every_orm_write_moves_updated_at(db_session, create_call):
    call = await create_call()
    await db_session.commit()
    call_id = call.id
    before = (await db_session.execute(select(Call.updated_at).where(Call.id == call_id))).scalar_one()

    await db_session.execute(update(Call).where(Call.id == call_id).values(status=CallStatusEnum.COMPLETED))
    await db_session.commit()
    db_session.expire_all()
    after_bulk = (await db_session.execute(select(Call.updated_at).where(Call.id == call_id))).scalar_one()

    assert after_bulk > before

    refreshed = (await db_session.execute(select(Call).where(Call.id == call_id))).scalar_one()
    refreshed.error = "touched"
    await db_session.commit()
    db_session.expire_all()
    after_flush = (await db_session.execute(select(Call.updated_at).where(Call.id == call_id))).scalar_one()

    assert after_flush > after_bulk


async def test_an_explicit_updated_at_is_not_overwritten(db_session, create_call):
    call = await create_call()
    await db_session.commit()
    call_id = call.id
    aged = datetime(2020, 1, 1, tzinfo=UTC)

    await db_session.execute(update(Call).where(Call.id == call_id).values(updated_at=aged))
    await db_session.commit()
    db_session.expire_all()

    stored = (await db_session.execute(select(Call.updated_at).where(Call.id == call_id))).scalar_one()
    assert stored == aged


async def test_the_demo_stops_ringing_the_same_number_all_day(
    test_client,
    test_assistant,
    create_call,
    db_session,
    monkeypatch,
):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+70005550000")
    app.state.demo_assistant = DemoAssistantInfo(
        assistant_id=test_assistant.id,
        workspace_id=test_assistant.workspace_id,
    )
    victim = "+70001112233"
    for _ in range(DEMO_CALLS_PER_NUMBER_PER_DAY):
        await create_call(called_number=victim)
    await db_session.commit()

    r = await test_client.post(
        "/calls/demo",
        json={"phone_number": victim, "context": None},
        headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
    )

    assert r.status_code == 429


async def test_a_campaign_by_another_workspace_never_locks_a_prospect_out_of_the_demo(
    db_session,
    create_call,
    test_user,
):
    prospect = "+70001112233"
    for _ in range(DEMO_CALLS_PER_NUMBER_PER_DAY):
        await create_call(called_number=prospect)
    await db_session.commit()

    assert await demo_quota_exceeded(db_session, test_user.workspace_id, prospect) == "number_daily"
    assert await demo_quota_exceeded(db_session, uuid4(), prospect) is None
    assert await demo_quota_exceeded(db_session, test_user.workspace_id, "+70009998877") is None
