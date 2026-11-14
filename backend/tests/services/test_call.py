from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, select, update

from src.ai.prompt_assembler import HUMAN_TRANSFER_HINT, NO_CALLBACK_RULE, NO_HUMAN_TRANSFER_RULE
from src.enums.assistant import AgentRoleEnum, BuiltinToolEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    MessageKindEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.models.call import Call
from src.models.workspace import Workspace
from src.schemas.assistant import AssistantUpdate
from src.schemas.call import AssistantConfigSnapshot, CallSummaryResponse
from src.services.assistant import AssistantService
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.call_session import CallSessionService
from src.services.demo import DEMO_WORKSPACE_SLUG


async def test_a_teammate_without_a_description_is_still_described_to_the_model(
    create_assistant,
    create_team,
    test_user,
    db_session,
):
    team = await create_team()
    coordinator = await create_assistant(name="Ресепшн")
    specialist = await create_assistant(name="Ирина")
    for assistant in (coordinator, specialist):
        assistant.team_id = team.id
    specialist.description = None
    specialist.specialty = "цены и тарифы"
    await db_session.commit()

    config = await CallService(db_session).load_assistant_config(coordinator.id, test_user.workspace_id)

    assert config is not None
    assert config.teammates[0].covers == "цены и тарифы"
    assert "- **Ирина**\n" not in config.system_prompt
    assert config.teammates[0].name == "Ирина"


async def test_get_call_for_workspace(test_call, test_user, db_session):
    call_service = CallService(db_session)
    await db_session.commit()

    result = await call_service.get_call_for_workspace(test_call.id, test_user.workspace_id)

    assert result is not None
    assert result.id == test_call.id


async def test_get_call_for_workspace_wrong_user(test_call, create_test_user, db_session):
    call_service = CallService(db_session)
    await db_session.commit()
    other_user = await create_test_user()

    result = await call_service.get_call_for_workspace(test_call.id, other_user.workspace_id)

    assert result is None


async def test_list_calls_by_workspace(test_user, create_call, db_session):
    call_service = CallService(db_session)
    for _ in range(3):
        await create_call()
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, page_size=100)

    assert total == 3
    assert len(calls) == 3


async def test_list_calls_for_workspace_pagination(test_user, create_call, db_session):
    call_service = CallService(db_session)
    for _ in range(5):
        await create_call()
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, page=1, page_size=2)
    calls_page2, _ = await call_service.list_calls_for_workspace(test_user.workspace_id, page=2, page_size=2)

    assert len(calls) == 2
    assert total == 5
    assert len(calls_page2) == 2


async def test_list_calls_keeps_read_work_page_bounded_without_loading_call_evidence(
    test_user,
    create_test_user,
    create_call,
    create_message,
    db_session,
):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    expected = []
    for index in range(5):
        call = await create_call(summary="возврат предоплаты", created_at=start + timedelta(minutes=index))
        expected.append(call.id)
        for sequence in range(12):
            await create_message(
                call.id,
                speaker=SpeakerEnum.SYSTEM,
                kind=MessageKindEnum.ACTION,
                sequence=sequence,
                content="provider result",
            )
    await create_call(owner=await create_test_user())
    await db_session.commit()
    db_session.expunge_all()
    service = CallService(db_session)
    statements = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        if not statement.startswith("SAVEPOINT "):
            statements.append(statement)

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        for size in (1, 5):
            statements.clear()
            calls, total = await service.list_calls_for_workspace(test_user.workspace_id, page_size=size)
            assert total == 5
            assert [call.id for call in calls] == list(reversed(expected))[:size]
            assert len(statements) == 2
            assert all("messages" not in statement for statement in statements)
            for call in calls:
                projected = CallSummaryResponse.model_validate(call)
                assert projected.assistant_name == "Test Assistant"
                assert "assistant_config" not in projected.model_dump()
                assert call.summary == "возврат предоплаты"
                for heavy in ("messages", "recording_peaks", "cost_details", "turn_tape", "assistant_config_history"):
                    assert heavy not in call.__dict__
    finally:
        event.remove(engine, "before_cursor_execute", capture)


async def test_list_calls_filter_by_search(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(called_number="+70001111111")
    await create_call(called_number="+70002222222")
    await create_call(called_number="+70001111333")
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, search="1111")

    assert total == 2
    assert all("1111" in c.called_number for c in calls)


async def test_list_calls_filter_by_status(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.ERROR)
    await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, status=CallStatusEnum.COMPLETED)

    assert total == 2
    assert all(c.status == CallStatusEnum.COMPLETED for c in calls)


async def test_list_calls_filter_by_direction(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(direction=CallDirectionEnum.OUTGOING)
    await create_call(direction=CallDirectionEnum.INCOMING)
    await create_call(direction=CallDirectionEnum.OUTGOING)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(
        test_user.workspace_id,
        direction=CallDirectionEnum.INCOMING,
    )

    assert total == 1
    assert calls[0].direction == CallDirectionEnum.INCOMING


async def test_list_calls_filter_by_sentiment(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(sentiment=SentimentEnum.POSITIVE)
    await create_call(sentiment=SentimentEnum.NEGATIVE)
    await create_call(sentiment=SentimentEnum.NEGATIVE)
    await create_call(sentiment=None)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(
        test_user.workspace_id,
        sentiment=SentimentEnum.NEGATIVE,
    )

    assert total == 2
    assert all(c.sentiment == SentimentEnum.NEGATIVE for c in calls)


async def test_list_calls_filter_by_assistant_id(test_user, create_call, create_assistant, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=assistant.id)
    await create_call()
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, assistant_id=assistant.id)

    assert total == 2
    assert all(c.assistant_id == assistant.id for c in calls)


async def test_get_queue_stats(create_call, test_user, db_session):
    call_service = CallService(db_session)
    await create_call(status=CallStatusEnum.QUEUED)
    await create_call(status=CallStatusEnum.PROCESSING)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.ERROR)
    await db_session.commit()

    stats = await call_service.get_queue_stats(test_user.workspace_id)

    assert stats.total_calls == 5
    assert stats.queued == 1
    assert stats.processing == 1
    assert stats.completed == 2
    assert stats.error == 1


async def test_get_queue_stats_isolates_workspaces(create_call, test_user, create_test_user, db_session):
    call_service = CallService(db_session)
    other = await create_test_user()
    await create_call(status=CallStatusEnum.PROCESSING, workspace_id=other.workspace_id)
    await create_call(status=CallStatusEnum.PROCESSING, workspace_id=other.workspace_id)
    await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()

    stats = await call_service.get_queue_stats(test_user.workspace_id)
    assert stats.total_calls == 1
    assert stats.queued == 1
    assert stats.processing == 0
    assert stats.active_calls == []


async def test_create_outbound_call(create_assistant, assistant_config_factory, create_phone_number, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    assistant_config = assistant_config_factory()
    phone = await create_phone_number(phone_number="+70005000111")

    admission = await call_service.create_outbound_call(
        called_number="+70001234567",
        outgoing_number="+70005000111",
        assistant_id=assistant.id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
    )
    assert admission.created is True
    call = admission.call
    await db_session.commit()

    assert call.id is not None
    assert call.assistant_id == assistant.id
    assert call.called_number == "+70001234567"
    assert call.outgoing_number == "+70005000111"
    assert call.phone_number_id == phone.id
    assert call.direction == CallDirectionEnum.OUTGOING
    assert call.status == CallStatusEnum.QUEUED


async def test_create_incoming_call(
    create_assistant,
    create_phone_number,
    assistant_config_factory,
    test_user,
    db_session,
):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    assistant_config = assistant_config_factory()
    phone = await create_phone_number(phone_number="+70001234567")

    call = await call_service.create_incoming_call(
        called_number="+70001234567",
        calling_number="+70007654321",
        call_sid="CA_TEST_INCOMING",
        assistant_id=assistant.id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
    )
    await db_session.commit()

    assert call.id is not None
    assert call.call_sid == "CA_TEST_INCOMING"
    assert call.direction == CallDirectionEnum.INCOMING
    assert call.status == CallStatusEnum.PROCESSING
    assert call.assistant_id == assistant.id
    assert call.phone_number_id == phone.id


async def test_load_assistant_config_with_assistant(create_assistant, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant(
        voice="vera",
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
        forward_phone_number="+70001234567",
        enabled_builtin_tools=["transfer"],
        role_type="sales_agent",
        transcript_email_recipients=["admin@example.com"],
    )
    assistant.enhanced_system_prompt = assistant.system_prompt + "\nУсвоенная рекомендация"
    await db_session.commit()

    config = await call_service.load_assistant_config(assistant.id, test_user.workspace_id)

    assert config is not None
    assert config.workspace_id == test_user.workspace_id
    assert config.name == assistant.name
    assert config.raw_system_prompt == assistant.enhanced_system_prompt
    assert config.voice == "vera"
    assert config.first_message == "Hello!"
    assert config.first_message_mode == "assistant-speaks-first"
    assert config.forward_phone_number == "+70001234567"
    assert config.enabled_builtin_tools == ["transfer"]
    assert HUMAN_TRANSFER_HINT in config.system_prompt
    assert NO_HUMAN_TRANSFER_RULE not in config.system_prompt
    assert config.role_type == "sales_agent"
    assert config.transcript_email_recipients == ["admin@example.com"]


@pytest.mark.parametrize("replace_role", [False, True])
async def test_disabling_transfer_retains_the_destination_without_granting_new_authority(
    create_assistant,
    test_user,
    db_session,
    replace_role,
):
    assistant = await create_assistant(
        forward_phone_number="+70001234567",
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
        role_type=AgentRoleEnum.SALES_AGENT,
    )
    service = CallService(db_session)
    captured_config = await service.load_assistant_config(assistant.id, test_user.workspace_id)
    assert captured_config is not None
    captured = AssistantConfigSnapshot(**captured_config.model_dump(exclude={"system_prompt"}))
    changes = {"enabled_builtin_tools": []}
    if replace_role:
        changes["role_type"] = AgentRoleEnum.SUPPORT_AGENT
    updated = await AssistantService(db_session).update_assistant(
        assistant.id,
        AssistantUpdate(**changes),
        test_user.workspace_id,
    )
    assert updated is not None
    await db_session.refresh(updated, ["forward_phone_number", "enabled_builtin_tools", "role_type"])

    assert updated.forward_phone_number == "+70001234567"
    assert updated.enabled_builtin_tools == []
    assert updated.role_type == (AgentRoleEnum.SUPPORT_AGENT if replace_role else AgentRoleEnum.SALES_AGENT)
    config = await service.load_assistant_config(assistant.id, test_user.workspace_id)
    assert config is not None
    assert config.forward_phone_number == "+70001234567"
    assert config.enabled_builtin_tools == []
    assert HUMAN_TRANSFER_HINT not in config.system_prompt
    assert NO_HUMAN_TRANSFER_RULE in config.system_prompt

    prepared_capture = await service.prepare_assistant_config(captured)
    assert prepared_capture.forward_phone_number == "+70001234567"
    assert prepared_capture.enabled_builtin_tools == [BuiltinToolEnum.TRANSFER]
    assert HUMAN_TRANSFER_HINT in prepared_capture.system_prompt
    assert NO_HUMAN_TRANSFER_RULE not in prepared_capture.system_prompt


async def test_a_specialist_with_no_documents_is_told_it_has_no_knowledge_base(
    create_assistant,
    test_user,
    db_session,
):
    specialist = await create_assistant(name="Менеджер по лечению")
    await db_session.commit()

    config = await CallService(db_session).load_assistant_config(specialist.id, test_user.workspace_id)

    assert config is not None
    assert "поиск по подключённой базе знаний" not in config.system_prompt


async def test_load_assistant_config_nonexistent_assistant(db_session, test_user):
    call_service = CallService(db_session)
    result = await call_service.load_assistant_config(uuid4(), test_user.workspace_id)

    assert result is None


async def test_hangup_call_success(create_call, db_session):
    call_service = CallService(db_session)

    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_HANGUP_TEST")
    await db_session.commit()

    with patch("src.services.call.terminate_call_leg", new=AsyncMock(return_value=True)):
        result = await call_service.hangup_call(call)

    assert result.status == CallStatusEnum.COMPLETED
    assert result.provider_terminated is True


async def test_hangup_call_provider_failure(create_call, db_session):
    call_service = CallService(db_session)

    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_HANGUP_FAIL")
    await db_session.commit()

    with patch("src.services.call.terminate_call_leg", new=AsyncMock(return_value=False)):
        result = await call_service.hangup_call(call)

    assert result.status == CallStatusEnum.COMPLETED
    assert result.provider_terminated is False


@pytest.mark.parametrize("public_demo", [False, True])
async def test_process_inbound_call_success(create_assistant, create_phone_number, test_user, db_session, public_demo):
    if public_demo:
        await db_session.execute(
            update(Workspace).where(Workspace.id == test_user.workspace_id).values(slug=DEMO_WORKSPACE_SLUG)
        )
    call_service = CallService(db_session)
    assistant = await create_assistant()
    phone = await create_phone_number(phone_number="+70005550200", assistant_id=assistant.id)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        trunk_id="ST_platform",
        platform_ingress=True,
        called_number="+70005550200",
        calling_number="+70008887777",
        call_sid="CA_INBOUND_SLOT_TEST",
    )

    assert result.success is True
    assert result.call is not None
    assert result.call.phone_number_id == phone.id
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True
    assert reason == ""
    config = await call_service.load_assistant_config(assistant.id, test_user.workspace_id)
    assert NO_CALLBACK_RULE not in config.system_prompt


async def test_process_inbound_call_is_idempotent_on_webhook_replay(
    create_assistant,
    create_phone_number,
    test_user,
    db_session,
):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(phone_number="+70005550210", assistant_id=assistant.id)
    await db_session.commit()

    args = {
        "called_number": "+70005550210",
        "calling_number": "+70008887777",
        "call_sid": "CA_REPLAY_TEST",
        "trunk_id": "ST_platform",
        "platform_ingress": True,
    }
    first = await call_service.process_inbound_call(**args)
    second = await call_service.process_inbound_call(**args)

    assert first.success and second.success
    assert first.call.id == second.call.id
    rows = (await db_session.execute(select(Call).where(Call.call_sid == "CA_REPLAY_TEST"))).scalars().all()
    assert len(rows) == 1


async def test_process_inbound_call_unknown_number(db_session):
    call_service = CallService(db_session)
    result = await call_service.process_inbound_call(
        trunk_id="ST_platform",
        platform_ingress=True,
        called_number="+70009999999",
        calling_number="+70008887777",
        call_sid="CA_UNKNOWN_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.UNKNOWN_NUMBER


async def test_process_inbound_call_on_an_unclaimed_pool_number(create_phone_number, db_session):
    phone = await create_phone_number(phone_number="+70005550001", status=PhoneNumberStatusEnum.ACTIVE)
    phone.workspace_id = None
    await db_session.commit()

    result = await CallService(db_session).process_inbound_call(
        trunk_id="ST_platform",
        platform_ingress=True,
        called_number="+70005550001",
        calling_number="+70008887777",
        call_sid="CA_UNCLAIMED",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.UNKNOWN_NUMBER


async def test_process_inbound_call_inactive_number(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(
        phone_number="+70005550202",
        assistant_id=assistant.id,
        status=PhoneNumberStatusEnum.RELEASED,
    )
    await db_session.commit()

    result = await call_service.process_inbound_call(
        trunk_id="ST_platform",
        platform_ingress=True,
        called_number="+70005550202",
        calling_number="+70008887777",
        call_sid="CA_INACTIVE_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.INACTIVE_NUMBER


async def test_process_inbound_call_no_assistant(create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    await create_phone_number(phone_number="+70005550203", assistant_id=None)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        trunk_id="ST_platform",
        platform_ingress=True,
        called_number="+70005550203",
        calling_number="+70008887777",
        call_sid="CA_NO_ASSISTANT",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.NO_ASSISTANT


async def test_process_inbound_call_billing_inactive(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(phone_number="+70005550204", assistant_id=assistant.id)
    await db_session.commit()

    with patch("src.services.call.can_workspace_make_calls", AsyncMock(return_value=(False, "no active subscription"))):
        result = await call_service.process_inbound_call(
            trunk_id="ST_platform",
            platform_ingress=True,
            called_number="+70005550204",
            calling_number="+70008887777",
            call_sid="CA_BILLING_INACTIVE",
        )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.BILLING_INACTIVE


async def test_get_outbound_call_for_bridge_attaches_processing_outbound(create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    found = await CallService(db_session).get_outbound_call_for_bridge(outbound_room_name(call.id))
    assert found is not None and found.id == call.id


async def test_get_outbound_call_for_bridge_ignores_inbound(create_call, db_session):
    call = await create_call(direction=CallDirectionEnum.INCOMING, status=CallStatusEnum.PROCESSING)
    assert await CallService(db_session).get_outbound_call_for_bridge(str(call.id)) is None


async def test_get_outbound_call_for_bridge_ignores_non_processing(create_call, db_session):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    assert await CallService(db_session).get_outbound_call_for_bridge(str(call.id)) is None


async def test_get_outbound_call_for_bridge_non_uuid_returns_none(db_session):
    assert await CallService(db_session).get_outbound_call_for_bridge("lk-room-not-a-uuid") is None


def _outbound_call(workspace_id, assistant_id):
    return CallService.build_outbound_call(
        called_number="+70001234567",
        outgoing_number="+70001234570",
        assistant_id=assistant_id,
        team_id=None,
        assistant_config={},
        workspace_id=workspace_id,
        currency=CurrencyEnum.RUB,
    )


async def _processing_outbound(db, workspace_id, assistant_id, **kw):
    call = _outbound_call(workspace_id, assistant_id, **kw)
    call.status = CallStatusEnum.PROCESSING
    db.add(call)
    await db.commit()
    return call


async def test_finalize_unanswered_records_no_connection_disposition(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert won is True
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.end_call_reason == EndCallReasonEnum.NO_ANSWER
    assert call.outcome == CallOutcomeEnum.NO_CONNECTION
    assert call.duration == 0


async def test_finalize_unanswered_is_idempotent(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    first = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    second = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert first is True and second is False


async def test_finalize_unanswered_skips_connected_call(db_session, test_user, test_assistant):
    call = _outbound_call(test_user.workspace_id, test_assistant.id)
    call.status = CallStatusEnum.COMPLETED
    db_session.add(call)
    await db_session.commit()
    won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert won is False
    await db_session.refresh(call)
    assert call.end_call_reason is None


@pytest.mark.parametrize("activated_first", [False, True])
async def test_media_claim_and_dial_rejection_have_one_owner(db_session, test_user, test_assistant, activated_first):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    sessions = CallSessionService(db_session)
    await sessions.acquire_slot(call.id, None, call.workspace_id)
    if activated_first:
        assert await sessions.activate_session(call.id, {})
    assert (
        await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.DIAL_REJECTED)
        is not activated_first
    )
    if not activated_first:
        assert await sessions.activate_session(call.id, {}) is None
    await db_session.refresh(call)
    assert call.end_call_reason == (None if activated_first else EndCallReasonEnum.DIAL_REJECTED)


@pytest.mark.parametrize("watchdog_first", [False, True])
async def test_refused_dial_survives_watchdog_in_either_order(db_session, test_user, test_assistant, watchdog_first):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    sessions = CallSessionService(db_session)
    if watchdog_first:
        await sessions._terminalize_wedged_calls([call.id])
    assert await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.DIAL_REJECTED)
    if not watchdog_first:
        await sessions._terminalize_wedged_calls([call.id])
    await db_session.refresh(call)
    assert (call.end_call_reason, call.duration, call.outcome) == (
        EndCallReasonEnum.DIAL_REJECTED,
        0,
        CallOutcomeEnum.NO_CONNECTION,
    )


async def test_a_blocked_inbound_call_is_recorded_not_silently_dropped(
    db_session,
    test_user,
    create_assistant,
    create_phone_number,
):
    assistant = await create_assistant()
    phone = await create_phone_number(assistant_id=assistant.id)
    service = CallService(db_session)

    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(False, "Баланс исчерпан."))):
        result = await service.process_inbound_call(
            trunk_id="ST_platform",
            platform_ingress=True,
            called_number=phone.phone_number,
            calling_number="+70005550000",
            call_sid="CA_blocked_1",
        )

    assert result.success is False
    rows = (await db_session.execute(select(Call).where(Call.call_sid == "CA_blocked_1"))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == CallStatusEnum.REJECTED
    assert rows[0].duration == 0
    assert "Баланс" in (rows[0].error or "")


async def test_a_blocked_call_is_recorded_once_per_sid(db_session, test_user, create_assistant, create_phone_number):
    assistant = await create_assistant()
    phone = await create_phone_number(assistant_id=assistant.id)
    service = CallService(db_session)

    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(False, "Баланс исчерпан."))):
        for _ in range(2):
            await service.process_inbound_call(
                trunk_id="ST_platform",
                platform_ingress=True,
                called_number=phone.phone_number,
                calling_number="+70005550000",
                call_sid="CA_blocked_2",
            )

    rows = (await db_session.execute(select(Call).where(Call.call_sid == "CA_blocked_2"))).scalars().all()
    assert len(rows) == 1
