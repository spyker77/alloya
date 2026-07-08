from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select

from src.enums.common import CurrencyEnum, LanguageEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
)
from src.models.call import Call
from src.schemas.call import TeammateRef
from src.services.call import CallService, resolve_call_budget_seconds
from src.utils.time_utils import utcnow


async def test_get_call_by_id(test_call, db_session):
    call_service = CallService(db_session)
    await db_session.commit()

    result = await call_service.get_call_by_id(test_call.id)

    assert result is not None
    assert result.id == test_call.id


async def test_get_call_by_id_not_found(db_session):
    call_service = CallService(db_session)
    result = await call_service.get_call_by_id(uuid4())

    assert result is None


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


async def test_list_calls_filter_by_search(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(called_number="+1111111111")
    await create_call(called_number="+2222222222")
    await create_call(called_number="+1111333333")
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
    await create_call()  # no assistant_id override, defaults to None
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
    phone = await create_phone_number(phone_number="+1555000111")

    call = await call_service.create_outbound_call(
        called_number="+1234567890",
        outgoing_number="+1555000111",
        assistant_id=assistant.id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
    )
    await db_session.commit()

    assert call.id is not None
    assert call.assistant_id == assistant.id
    assert call.called_number == "+1234567890"
    assert call.outgoing_number == "+1555000111"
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
    phone = await create_phone_number(phone_number="+1234567890")

    call = await call_service.create_incoming_call(
        called_number="+1234567890",
        calling_number="+0987654321",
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
        language=LanguageEnum.RU,
        voice="coral",
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
        max_duration_seconds=600,
        forward_phone_number="+1234567890",
        enabled_builtin_tools=["transfer"],
        role_type="sales_agent",
        transcript_email_recipients=["admin@example.com"],
    )
    await db_session.commit()

    config = await call_service.load_assistant_config(assistant.id, test_user.workspace_id)

    assert config is not None
    assert config.workspace_id == test_user.workspace_id
    assert config.name == assistant.name
    assert config.voice == "coral"
    assert config.language == "ru"
    assert config.first_message == "Hello!"
    assert config.first_message_mode == "assistant-speaks-first"
    assert config.max_duration_seconds == 600
    assert config.forward_phone_number == "+1234567890"
    assert config.enabled_builtin_tools == ["transfer"]
    assert config.role_type == "sales_agent"
    assert config.transcript_email_recipients == ["admin@example.com"]


async def test_load_assistant_config_nonexistent_assistant(db_session, test_user):
    call_service = CallService(db_session)
    result = await call_service.load_assistant_config(uuid4(), test_user.workspace_id)

    assert result is None


async def test_get_call_by_sid(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(call_sid="CA_TEST_SID_123")
    await db_session.commit()

    result = await call_service.get_call_by_sid("CA_TEST_SID_123")

    assert result is not None
    assert result.id == call.id


async def test_get_call_by_sid_not_found(db_session):
    call_service = CallService(db_session)
    result = await call_service.get_call_by_sid("CA_UNKNOWN")
    assert result is None


async def test_get_call_by_sid_for_workspace(create_call, test_user, db_session):
    call_service = CallService(db_session)
    call = await create_call(call_sid="CA_WORKSPACE_SID")
    await db_session.commit()

    result = await call_service.get_call_by_sid_for_workspace("CA_WORKSPACE_SID", test_user.workspace_id)

    assert result is not None
    assert result.id == call.id


async def test_get_call_by_sid_for_workspace_wrong_workspace(create_call, create_test_user, db_session):
    call_service = CallService(db_session)
    await create_call(call_sid="CA_OTHER_WORKSPACE")
    await db_session.commit()
    other_user = await create_test_user()

    result = await call_service.get_call_by_sid_for_workspace("CA_OTHER_WORKSPACE", other_user.workspace_id)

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

    # Should still mark as completed locally.
    assert result.status == CallStatusEnum.COMPLETED
    assert result.provider_terminated is False


async def test_process_inbound_call_success(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    phone = await create_phone_number(phone_number="+14155550200", assistant_id=assistant.id)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550200",
        calling_number="+19998887777",
        call_sid="CA_INBOUND_SLOT_TEST",
    )

    assert result.success is True
    assert result.call is not None
    assert result.call.phone_number_id == phone.id


async def test_process_inbound_call_is_idempotent_on_webhook_replay(
    create_assistant,
    create_phone_number,
    test_user,
    db_session,
):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(phone_number="+14155550210", assistant_id=assistant.id)
    await db_session.commit()

    args = {"called_number": "+14155550210", "calling_number": "+19998887777", "call_sid": "CA_REPLAY_TEST"}
    first = await call_service.process_inbound_call(**args)
    second = await call_service.process_inbound_call(**args)

    assert first.success and second.success
    assert first.call.id == second.call.id
    rows = (await db_session.execute(select(Call).where(Call.call_sid == "CA_REPLAY_TEST"))).scalars().all()
    assert len(rows) == 1


async def test_process_inbound_call_unknown_number(db_session):
    call_service = CallService(db_session)
    result = await call_service.process_inbound_call(
        called_number="+19999999999",
        calling_number="+19998887777",
        call_sid="CA_UNKNOWN_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.UNKNOWN_NUMBER


async def test_process_inbound_call_inactive_number(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(
        phone_number="+14155550202",
        assistant_id=assistant.id,
        status=PhoneNumberStatusEnum.RELEASED,
    )
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550202",
        calling_number="+19998887777",
        call_sid="CA_INACTIVE_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.INACTIVE_NUMBER


async def test_process_inbound_call_no_assistant(create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    await create_phone_number(phone_number="+14155550203", assistant_id=None)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550203",
        calling_number="+19998887777",
        call_sid="CA_NO_ASSISTANT",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.NO_ASSISTANT


async def test_process_inbound_call_billing_inactive(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(phone_number="+14155550204", assistant_id=assistant.id)
    await db_session.commit()

    with patch("src.services.call.can_workspace_make_calls", AsyncMock(return_value=(False, "no active subscription"))):
        result = await call_service.process_inbound_call(
            called_number="+14155550204",
            calling_number="+19998887777",
            call_sid="CA_BILLING_INACTIVE",
        )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.BILLING_INACTIVE


async def test_get_outbound_call_for_bridge_attaches_processing_outbound(create_call, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)  # OUTGOING by default
    found = await CallService(db_session).get_outbound_call_for_bridge(str(call.id))
    assert found is not None and found.id == call.id


async def test_get_outbound_call_for_bridge_ignores_inbound(create_call, db_session):
    call = await create_call(direction=CallDirectionEnum.INCOMING, status=CallStatusEnum.PROCESSING)
    assert await CallService(db_session).get_outbound_call_for_bridge(str(call.id)) is None


async def test_get_outbound_call_for_bridge_ignores_non_processing(create_call, db_session):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    assert await CallService(db_session).get_outbound_call_for_bridge(str(call.id)) is None


async def test_get_outbound_call_for_bridge_non_uuid_returns_none(db_session):
    assert await CallService(db_session).get_outbound_call_for_bridge("lk-room-not-a-uuid") is None


def _retry_parent_call(
    workspace_id,
    assistant_id,
    auto_retry=True,
    max_attempts=3,
    delay=60,
    retry_count=0,
    parent_call_id=None,
):
    return CallService.build_outbound_call(
        called_number="+79991234567",
        outgoing_number="+74951234567",
        assistant_id=assistant_id,
        team_id=None,
        assistant_config={
            "auto_retry_enabled": auto_retry,
            "auto_retry_max_attempts": max_attempts,
            "auto_retry_delay_minutes": delay,
        },
        workspace_id=workspace_id,
        currency=CurrencyEnum.RUB,
        retry_count=retry_count,
        parent_call_id=parent_call_id,
    )


async def test_maybe_schedule_retry_creates_scheduled_retry(db_session, test_user, test_assistant):
    call = _retry_parent_call(test_user.workspace_id, test_assistant.id)
    db_session.add(call)
    await db_session.commit()
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        retry = await CallService.maybe_schedule_retry(db_session, call)
    assert retry is not None
    assert retry.retry_count == 1
    assert retry.parent_call_id == call.id
    assert retry.status == CallStatusEnum.SCHEDULED
    assert retry.called_number == call.called_number
    assert retry.scheduled_at > utcnow() + timedelta(minutes=59)


async def test_maybe_schedule_retry_skips_when_disabled(db_session, test_user, test_assistant):
    call = _retry_parent_call(test_user.workspace_id, test_assistant.id, auto_retry=False)
    db_session.add(call)
    await db_session.commit()
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        assert await CallService.maybe_schedule_retry(db_session, call) is None


async def test_maybe_schedule_retry_respects_max_attempts(db_session, test_user, test_assistant):
    call = _retry_parent_call(test_user.workspace_id, test_assistant.id, max_attempts=3, retry_count=3)
    db_session.add(call)
    await db_session.commit()
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        assert await CallService.maybe_schedule_retry(db_session, call) is None


async def test_maybe_schedule_retry_blocked_by_billing(db_session, test_user, test_assistant):
    call = _retry_parent_call(test_user.workspace_id, test_assistant.id)
    db_session.add(call)
    await db_session.commit()
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(False, "Bundle exhausted"))):
        assert await CallService.maybe_schedule_retry(db_session, call) is None


async def test_maybe_schedule_retry_chain_roots_at_original(db_session, test_user, test_assistant):
    original = _retry_parent_call(test_user.workspace_id, test_assistant.id)
    db_session.add(original)
    await db_session.commit()
    intermediate = _retry_parent_call(
        test_user.workspace_id, test_assistant.id, retry_count=1, parent_call_id=original.id
    )
    db_session.add(intermediate)
    await db_session.commit()
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        retry = await CallService.maybe_schedule_retry(db_session, intermediate)
    assert retry is not None
    assert retry.retry_count == 2
    assert retry.parent_call_id == original.id  # roots at the original dial, not the intermediate retry


async def _processing_outbound(db, workspace_id, assistant_id, **kw):
    call = _retry_parent_call(workspace_id, assistant_id, **kw)
    call.status = CallStatusEnum.PROCESSING
    db.add(call)
    await db.commit()
    return call


async def test_finalize_unanswered_sets_disposition_and_retries(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert won is True
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.end_call_reason == EndCallReasonEnum.NO_ANSWER
    assert call.outcome == CallOutcomeEnum.NO_CONNECTION
    assert call.duration == 0
    retries = (await db_session.execute(select(Call).where(Call.parent_call_id == call.id))).scalars().all()
    assert len(retries) == 1 and retries[0].retry_count == 1


async def test_finalize_unanswered_is_idempotent(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        first = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
        second = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert first is True and second is False  # atomic guard wins exactly once
    retries = (await db_session.execute(select(Call).where(Call.parent_call_id == call.id))).scalars().all()
    assert len(retries) == 1  # one retry despite two finalize calls


async def test_finalize_unanswered_skips_connected_call(db_session, test_user, test_assistant):
    call = _retry_parent_call(test_user.workspace_id, test_assistant.id)
    call.status = CallStatusEnum.COMPLETED  # already connected + finalized in-band
    db_session.add(call)
    await db_session.commit()
    won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.NO_ANSWER)
    assert won is False
    await db_session.refresh(call)
    assert call.end_call_reason is None  # untouched
    retries = (await db_session.execute(select(Call).where(Call.parent_call_id == call.id))).scalars().all()
    assert len(retries) == 0


async def test_finalize_unanswered_busy_no_retry_when_disabled(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id, auto_retry=False)
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.BUSY)
    assert won is True
    await db_session.refresh(call)
    assert call.end_call_reason == EndCallReasonEnum.BUSY
    retries = (await db_session.execute(select(Call).where(Call.parent_call_id == call.id))).scalars().all()
    assert len(retries) == 0  # disposition set, but auto-retry disabled


async def test_finalize_unanswered_error_reason_not_retried(db_session, test_user, test_assistant):
    call = await _processing_outbound(db_session, test_user.workspace_id, test_assistant.id)
    with patch("src.services.call.can_workspace_make_calls", new=AsyncMock(return_value=(True, ""))):
        won = await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.ERROR)
    assert won is True
    retries = (await db_session.execute(select(Call).where(Call.parent_call_id == call.id))).scalars().all()
    assert len(retries) == 0  # ERROR is not a retryable reason


async def test_budget_solo_uses_own_value(db_session, assistant_config_factory):
    config = assistant_config_factory(max_duration_seconds=420, teammates=[])
    assert await resolve_call_budget_seconds(db_session, config) == 420


async def test_budget_team_sums_entry_plus_teammates(db_session, assistant_config_factory, create_assistant):
    teammate_b = await create_assistant(max_duration_seconds=180)
    teammate_c = await create_assistant(max_duration_seconds=600)
    config = assistant_config_factory(
        max_duration_seconds=300,
        teammates=[
            TeammateRef(assistant_id=teammate_b.id, name="B"),
            TeammateRef(assistant_id=teammate_c.id, name="C"),
        ],
    )
    # The whole team conversation gets entry + B + C, not just the entry's solo-sized 300.
    assert await resolve_call_budget_seconds(db_session, config) == 300 + 180 + 600


async def test_budget_ignores_missing_teammate(db_session, assistant_config_factory, create_assistant):
    teammate_b = await create_assistant(max_duration_seconds=180)
    config = assistant_config_factory(
        max_duration_seconds=300,
        teammates=[
            TeammateRef(assistant_id=teammate_b.id, name="B"),
            TeammateRef(assistant_id=uuid4(), name="deleted-ghost"),  # no such assistant row
        ],
    )
    assert await resolve_call_budget_seconds(db_session, config) == 300 + 180  # ghost contributes 0


async def test_budget_ignores_cross_workspace_teammate(
    db_session,
    assistant_config_factory,
    create_assistant,
    create_test_user,
):
    other = await create_test_user()
    foreign = await create_assistant(owner=other, max_duration_seconds=999)  # another workspace
    ours = await create_assistant(max_duration_seconds=180)
    config = assistant_config_factory(
        max_duration_seconds=300,
        teammates=[
            TeammateRef(assistant_id=ours.id, name="ours"),
            TeammateRef(assistant_id=foreign.id, name="foreign"),
        ],
    )
    # The workspace filter must exclude the foreign assistant — no cross-tenant budget bleed.
    assert await resolve_call_budget_seconds(db_session, config) == 300 + 180


async def test_budget_duplicate_teammate_refs_not_double_counted(
    db_session,
    assistant_config_factory,
    create_assistant,
):
    teammate_b = await create_assistant(max_duration_seconds=180)
    config = assistant_config_factory(
        max_duration_seconds=300,
        teammates=[
            TeammateRef(assistant_id=teammate_b.id, name="B"),
            TeammateRef(assistant_id=teammate_b.id, name="B-again"),  # same id twice
        ],
    )
    assert await resolve_call_budget_seconds(db_session, config) == 300 + 180  # summed once, not twice


async def test_budget_boundary_values(db_session, assistant_config_factory, create_assistant):
    big = await create_assistant(max_duration_seconds=3600)  # schema max
    config = assistant_config_factory(
        max_duration_seconds=30,  # schema min
        teammates=[TeammateRef(assistant_id=big.id, name="big")],
    )
    assert await resolve_call_budget_seconds(db_session, config) == 30 + 3600
