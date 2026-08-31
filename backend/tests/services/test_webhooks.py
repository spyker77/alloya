import asyncio
import inspect
from datetime import timedelta

import httpx2
import pytest
from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from tests._webhook_receiver import Receiver

import src.services.webhook as webhook_service_module
from src.enums.billing import SubscriptionStatusEnum
from src.enums.campaign import CampaignStatusEnum
from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberStatusEnum,
)
from src.enums.webhook import WebhookDeliveryStatusEnum, WebhookEndpointStatusEnum, WebhookEventTypeEnum
from src.models.billing import LOW_BALANCE_ALERT_COOLDOWN, LOW_BALANCE_THRESHOLD_MINOR, mark_low_balance_alert
from src.models.campaign import Campaign
from src.models.integration import IntegrationConnection
from src.models.webhook import WebhookDelivery, WebhookEndpoint, WebhookEvent
from src.services.call_state import terminalize_call
from src.services.integration_state import set_connection_status
from src.services.phone_number_state import set_phone_status
from src.services.subscription_state import transition
from src.services.webhook import (
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    WebhookService,
    deliver_due_webhooks,
    delivery_transport,
    fan_out_deliveries,
    materialize_events,
)
from src.taskiq.tasks.webhook import dispatch_webhooks_task
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError
from src.utils.time_utils import utcnow


@pytest.fixture
async def receiver():
    r = Receiver()
    yield r
    await r.stop()


async def make_endpoint(
    db,
    workspace_id,
    url,
    status=WebhookEndpointStatusEnum.ACTIVE,
    event_types=None,
) -> tuple[WebhookEndpoint, str]:
    service = WebhookService(db)
    secret = "s" * 32
    ciphertext, version = service.crypto.encrypt_string(secret)
    endpoint = WebhookEndpoint(
        url=url,
        description=None,
        event_types=[e.value for e in event_types] if event_types else None,
        encrypted_secret=ciphertext,
        encryption_key_version=version,
        status=status,
        workspace_id=workspace_id,
    )
    db.add(endpoint)
    await db.commit()
    return endpoint, secret


async def run_pipeline(db, transport):
    await materialize_events(db)
    await fan_out_deliveries(db)
    return await deliver_due_webhooks(db, transport)


@pytest.fixture
def plain_transport():
    return httpx2.AsyncHTTPTransport()


async def test_a_finished_call_reaches_the_endpoint_with_a_verifiable_signature(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    _, secret = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow(), duration=42)
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["delivered"] == 1
    assert len(receiver.received) == 1
    sent = receiver.received[0]
    assert sent.signature_is_valid(secret)
    body = sent.json()
    assert body["type"] == WebhookEventTypeEnum.CALL_FINISHED.value
    assert body["data"]["call_id"] == str(call.id)
    assert body["data"]["duration"] == 42
    assert body["api_version"]
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.status is WebhookDeliveryStatusEnum.DELIVERED
    assert delivery.last_status_code == 200


async def test_a_tampered_body_fails_the_signature_an_independent_implementation_computes(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    _, secret = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    sent = receiver.received[0]
    assert sent.signature_is_valid(secret)
    sent.body = sent.body.replace(b'"duration"', b'"durat10n"')
    assert not sent.signature_is_valid(secret)
    assert not sent.signature_is_valid("a different secret")


async def test_running_the_pipeline_twice_never_delivers_the_same_call_twice(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    first = await run_pipeline(db_session, plain_transport)
    second = await run_pipeline(db_session, plain_transport)

    assert first["delivered"] == 1
    assert second["attempted"] == 0
    assert len(receiver.received) == 1
    assert len((await db_session.execute(select(WebhookEvent))).scalars().all()) == 1


async def test_a_failing_endpoint_walks_the_retry_ladder_then_gives_up(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    receiver.status_codes = [500]
    endpoint, _ = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    seen = []
    for _ in range(MAX_ATTEMPTS + 1):
        await run_pipeline(db_session, plain_transport)
        delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
        await db_session.refresh(delivery)
        seen.append((delivery.status, delivery.attempts))
        if delivery.next_attempt_at is not None:
            delivery.next_attempt_at = utcnow() - timedelta(seconds=1)
            await db_session.commit()

    assert [s for s, _ in seen[:-1]] == [WebhookDeliveryStatusEnum.PENDING] * (MAX_ATTEMPTS - 1) + [
        WebhookDeliveryStatusEnum.FAILED
    ]
    assert seen[-1] == (WebhookDeliveryStatusEnum.FAILED, MAX_ATTEMPTS)
    assert len(receiver.received) == MAX_ATTEMPTS
    await db_session.refresh(endpoint)
    assert endpoint.consecutive_failures == MAX_ATTEMPTS


async def test_a_transient_failure_recovers_and_clears_the_failure_streak(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    receiver.status_codes = [503, 200]
    endpoint, _ = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.status is WebhookDeliveryStatusEnum.PENDING
    assert delivery.last_status_code == 503
    delivery.next_attempt_at = utcnow() - timedelta(seconds=1)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    await db_session.refresh(delivery)
    await db_session.refresh(endpoint)
    assert delivery.status is WebhookDeliveryStatusEnum.DELIVERED
    assert delivery.attempts == 2
    assert endpoint.consecutive_failures == 0


async def test_a_delivery_is_not_retried_before_its_backoff_elapses(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    receiver.status_codes = [500]
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    stats = await run_pipeline(db_session, plain_transport)

    assert stats["attempted"] == 0
    assert len(receiver.received) == 1
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.next_attempt_at > utcnow()
    assert delivery.next_attempt_at <= utcnow() + timedelta(seconds=RETRY_DELAYS_SECONDS[0] + 5)


async def test_one_broken_endpoint_never_blocks_a_healthy_one(db_session, test_user, create_call, plain_transport):
    healthy, healthy_secret = Receiver(), None
    broken = Receiver(status_codes=[500])
    healthy_url, broken_url = await healthy.start(), await broken.start()
    try:
        _, healthy_secret = await make_endpoint(db_session, test_user.workspace_id, healthy_url)
        await make_endpoint(db_session, test_user.workspace_id, broken_url)
        await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
        await db_session.commit()

        stats = await run_pipeline(db_session, plain_transport)

        assert stats["delivered"] == 1
        assert stats["retrying"] == 1
        assert len(healthy.received) == 1
        assert healthy.received[0].signature_is_valid(healthy_secret)
    finally:
        await healthy.stop()
        await broken.stop()


async def test_a_disabled_endpoint_receives_nothing(db_session, test_user, create_call, receiver, plain_transport):
    await make_endpoint(
        db_session,
        test_user.workspace_id,
        await receiver.start(),
        status=WebhookEndpointStatusEnum.DISABLED,
    )
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["attempted"] == 0
    assert receiver.received == []
    assert (await db_session.execute(select(WebhookEvent))).scalars().all() == []


async def test_finished_promises_only_what_is_known_before_analysis_runs(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow(), duration=17)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    finished = receiver.received[0].json()

    assert finished["type"] == WebhookEventTypeEnum.CALL_FINISHED.value
    assert "outcome" not in finished["data"]
    assert "summary" not in finished["data"]
    assert finished["data"]["duration"] == 17

    call.summary = "Клиент записался на маникюр"
    call.outcome = CallOutcomeEnum.RESOLVED
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    analyzed = receiver.received[1].json()
    assert analyzed["type"] == WebhookEventTypeEnum.CALL_ANALYZED.value
    assert analyzed["data"]["summary"] == "Клиент записался на маникюр"
    assert analyzed["data"]["outcome"] == CallOutcomeEnum.RESOLVED.value
    assert analyzed["id"] != finished["id"]


async def test_a_call_in_progress_emits_started_and_later_finished_exactly_once_each(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    call = await create_call(status=CallStatusEnum.PROCESSING, started_at=utcnow())
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    assert [r.json()["type"] for r in receiver.received] == [WebhookEventTypeEnum.CALL_STARTED.value]

    call.status = CallStatusEnum.COMPLETED
    call.ended_at = utcnow()
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == [
        WebhookEventTypeEnum.CALL_STARTED.value,
        WebhookEventTypeEnum.CALL_FINISHED.value,
    ]


async def test_a_workspace_never_receives_another_workspaces_call(
    db_session,
    test_user,
    create_test_user,
    create_call,
    receiver,
    plain_transport,
):
    other = await create_test_user()
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(owner=other, status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["attempted"] == 0
    assert receiver.received == []


async def test_a_call_that_ended_before_the_endpoint_existed_is_not_replayed(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow() - timedelta(days=3))
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["attempted"] == 0
    assert receiver.received == []


async def test_an_endpoint_pointing_at_our_own_network_is_refused_at_creation(db_session, test_user):
    service = WebhookService(db_session)

    for hostile in ("https://127.0.0.1/hook", "https://169.254.169.254/latest/meta-data", "https://10.5.0.2/hook"):
        with pytest.raises(UnsafeUrlError):
            await service.create_endpoint(test_user.workspace_id, hostile, None, None)

    assert (await db_session.execute(select(WebhookEndpoint))).scalars().all() == []


def test_the_shipped_transport_is_the_ssrf_pinning_one():
    assert isinstance(delivery_transport(), SafeResolvingTransport)


def test_the_delivery_task_hands_the_guarded_transport_to_the_sender():
    source = inspect.getsource(dispatch_webhooks_task.original_func)

    assert "delivery_transport()" in source


async def test_a_hanging_endpoint_is_cut_off_and_retried_rather_than_stalling_the_batch(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
    monkeypatch,
):
    monkeypatch.setattr("src.services.webhook.DELIVERY_TIMEOUT_SECONDS", 0.2)
    receiver.delay_seconds = 5
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["retrying"] == 1
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.status is WebhookDeliveryStatusEnum.PENDING
    assert delivery.last_status_code is None
    assert "Timeout" in (delivery.last_error or "") or "timeout" in (delivery.last_error or "").lower()


async def test_a_redirect_is_never_followed(db_session, test_user, create_call, receiver, plain_transport):
    receiver.status_codes = [302]
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["delivered"] == 0
    assert stats["retrying"] == 1
    assert len(receiver.received) == 1
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.last_status_code == 302


async def test_an_endpoint_that_refuses_the_connection_is_recorded_not_raised(
    db_session,
    test_user,
    create_call,
    plain_transport,
):
    dead = Receiver()
    url = await dead.start()
    await dead.stop()
    await make_endpoint(db_session, test_user.workspace_id, url)
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert stats["retrying"] == 1
    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    assert delivery.last_status_code is None
    assert delivery.last_error


async def test_an_inbound_call_reports_the_caller_not_our_own_number(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(
        status=CallStatusEnum.COMPLETED,
        ended_at=utcnow(),
        direction=CallDirectionEnum.INCOMING,
        called_number="+74950000001",
        outgoing_number="+79161234567",
    )
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    data = receiver.received[0].json()["data"]
    assert data["direction"] == CallDirectionEnum.INCOMING.value
    assert data["counterparty_number"] == "+79161234567"


async def test_the_claim_query_is_the_one_that_stops_two_workers_colliding(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
    monkeypatch,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    compiled: list[str] = []
    real = webhook_service_module.lock_rows_skipping_locked

    async def spy(db, stmt, of=None):
        compiled.append(str(stmt.with_for_update(of=of, skip_locked=True).compile(dialect=postgresql.dialect())))
        return await real(db, stmt, of=of)

    monkeypatch.setattr(webhook_service_module, "lock_rows_skipping_locked", spy)
    await run_pipeline(db_session, plain_transport)

    assert len(compiled) == 1
    assert "FOR UPDATE OF webhook_deliveries SKIP LOCKED" in compiled[0]
    assert "webhook_deliveries.status" in compiled[0]


async def test_the_database_refuses_a_duplicate_event_even_if_the_filter_is_bypassed(
    db_session,
    test_user,
    create_call,
    receiver,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)

    duplicate = pg_insert(WebhookEvent).values(
        event_type=WebhookEventTypeEnum.CALL_FINISHED,
        payload={},
        occurred_at=utcnow(),
        workspace_id=test_user.workspace_id,
        call_id=call.id,
    )
    recorded = await db_session.execute(
        duplicate.on_conflict_do_nothing(
            index_elements=["call_id", "event_type"],
            index_where=WebhookEvent.call_id.isnot(None),
        )
    )
    await db_session.commit()

    assert recorded.rowcount == 0
    with pytest.raises(IntegrityError):
        await db_session.execute(duplicate)
    await db_session.rollback()


async def test_two_events_of_different_types_for_one_call_are_both_allowed(
    db_session,
    test_user,
    create_call,
    receiver,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    call = await create_call(status=CallStatusEnum.PROCESSING, started_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)

    call.status = CallStatusEnum.COMPLETED
    call.ended_at = utcnow()
    await db_session.commit()
    await materialize_events(db_session)

    types = (await db_session.execute(select(WebhookEvent.event_type))).scalars().all()
    assert sorted(t.value for t in types) == [
        WebhookEventTypeEnum.CALL_FINISHED.value,
        WebhookEventTypeEnum.CALL_STARTED.value,
    ]


async def test_the_standard_webhooks_headers_verify_with_an_independent_spec_implementation(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    secret = webhook_service_module.new_secret()
    service = WebhookService(db_session)
    ciphertext, version = service.crypto.encrypt_string(secret)
    db_session.add(
        WebhookEndpoint(
            url=await receiver.start(),
            description=None,
            encrypted_secret=ciphertext,
            encryption_key_version=version,
            status=WebhookEndpointStatusEnum.ACTIVE,
            workspace_id=test_user.workspace_id,
        )
    )
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert secret.startswith("whsec_")
    sent = receiver.received[0]
    assert sent.standard_signature_is_valid(secret)
    assert not sent.standard_signature_is_valid(webhook_service_module.new_secret())
    assert sent.headers["webhook-id"] == sent.json()["id"]
    assert sent.headers["webhook-timestamp"].isdigit()


async def test_rotation_co_signs_with_the_old_secret_until_the_grace_expires(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    service = WebhookService(db_session)
    old_secret = webhook_service_module.new_secret()
    ciphertext, version = service.crypto.encrypt_string(old_secret)
    endpoint = WebhookEndpoint(
        url=await receiver.start(),
        description=None,
        encrypted_secret=ciphertext,
        encryption_key_version=version,
        status=WebhookEndpointStatusEnum.ACTIVE,
        workspace_id=test_user.workspace_id,
    )
    db_session.add(endpoint)
    await db_session.commit()
    rotated = await service.rotate_secret(test_user.workspace_id, endpoint.id)
    _, new_secret_value = rotated

    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    in_window = receiver.received[0]
    assert len(in_window.headers["webhook-signature"].split(" ")) == 2
    assert in_window.standard_signature_is_valid(old_secret)
    assert in_window.standard_signature_is_valid(new_secret_value)
    assert in_window.signature_is_valid(new_secret_value)
    assert not in_window.signature_is_valid(old_secret)

    endpoint.previous_secret_expires_at = utcnow() - timedelta(seconds=1)
    await db_session.commit()
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    assert call is not None
    after_window = receiver.received[1]
    assert len(after_window.headers["webhook-signature"].split(" ")) == 1
    assert after_window.standard_signature_is_valid(new_secret_value)
    assert not after_window.standard_signature_is_valid(old_secret)


async def test_two_slow_endpoints_are_delivered_in_parallel_not_in_series(
    db_session,
    test_user,
    create_call,
    plain_transport,
):
    first, second = Receiver(delay_seconds=0.8), Receiver(delay_seconds=0.8)
    urls = [await first.start(), await second.start()]
    try:
        for url in urls:
            await make_endpoint(db_session, test_user.workspace_id, url)
        await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
        await db_session.commit()
        await materialize_events(db_session)
        await fan_out_deliveries(db_session)

        loop = asyncio.get_running_loop()
        started = loop.time()
        stats = await deliver_due_webhooks(db_session, plain_transport)
        elapsed = loop.time() - started

        assert stats["delivered"] == 2
        assert elapsed < 1.4
    finally:
        await first.stop()
        await second.stop()


async def test_the_sweep_terminalizing_a_call_nudges_the_dispatcher_immediately(
    db_session,
    test_user,
    create_call,
    monkeypatch,
):
    kicked = []

    async def spy_kiq():
        kicked.append(True)

    monkeypatch.setattr("src.taskiq.tasks.webhook.dispatch_webhooks_task.kiq", spy_kiq)
    call = await create_call(status=CallStatusEnum.PROCESSING, started_at=utcnow())
    await db_session.commit()

    assert await terminalize_call(db_session, call.id, CallStatusEnum.COMPLETED, EndCallReasonEnum.SILENCE_TIMEOUT)
    assert kicked == [True]


async def test_the_analyzed_payload_carries_the_structured_data_the_assistant_captured(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    secret = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    booking = {"name": "Иван", "service": "чистка", "when": "2026-09-02T10:00:00+03:00"}
    await create_call(
        status=CallStatusEnum.COMPLETED,
        ended_at=utcnow(),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_extracted_data=booking,
    )
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert secret is not None
    analyzed = next(r for r in receiver.received if r.json()["type"] == "call.analyzed")
    assert analyzed.json()["data"]["extracted_data"] == booking


async def test_an_endpoint_subscribed_to_one_event_never_receives_the_others(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(
        db_session,
        test_user.workspace_id,
        await receiver.start(),
        event_types=[WebhookEventTypeEnum.CALL_ANALYZED],
    )
    await create_call(
        status=CallStatusEnum.COMPLETED,
        ended_at=utcnow(),
        started_at=utcnow(),
        outcome=CallOutcomeEnum.RESOLVED,
    )
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["call.analyzed"]


async def test_two_endpoints_in_one_workspace_each_get_only_what_they_asked_for(
    db_session,
    test_user,
    create_call,
    plain_transport,
):
    analyzed_only, everything = Receiver(), Receiver()
    urls = [await analyzed_only.start(), await everything.start()]
    try:
        await make_endpoint(
            db_session, test_user.workspace_id, urls[0], event_types=[WebhookEventTypeEnum.CALL_ANALYZED]
        )
        await make_endpoint(db_session, test_user.workspace_id, urls[1])
        call = await create_call(status=CallStatusEnum.PROCESSING, started_at=utcnow())
        await db_session.commit()
        await run_pipeline(db_session, plain_transport)

        call.status = CallStatusEnum.COMPLETED
        call.ended_at = utcnow()
        call.outcome = CallOutcomeEnum.RESOLVED
        await db_session.commit()
        await run_pipeline(db_session, plain_transport)

        assert [r.json()["type"] for r in analyzed_only.received] == ["call.analyzed"]
        assert sorted(r.json()["type"] for r in everything.received) == [
            "call.analyzed",
            "call.finished",
            "call.started",
        ]
    finally:
        await analyzed_only.stop()
        await everything.stop()


async def test_a_campaign_stopped_early_is_reported_like_one_that_ran_to_the_end(
    db_session,
    test_user,
    test_assistant,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    campaign = Campaign(
        name="Прерванная",
        status=CampaignStatusEnum.STOPPED,
        completed_at=utcnow(),
        call_list=[{"phone": "+79990000001"}],
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
    )
    db_session.add(campaign)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["campaign.finished"]
    assert receiver.received[0].json()["data"]["status"] == CampaignStatusEnum.STOPPED.value


async def test_a_completed_campaign_is_delivered_once_with_its_plan_size(
    db_session,
    test_user,
    test_assistant,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    campaign = Campaign(
        name="Напоминания",
        status=CampaignStatusEnum.COMPLETED,
        completed_at=utcnow(),
        call_list=[{"phone": "+79990000001"}, {"phone": "+79990000002"}],
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
    )
    db_session.add(campaign)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["campaign.finished"]
    data = receiver.received[0].json()["data"]
    assert data["campaign_id"] == str(campaign.id)
    assert data["planned_calls"] == 2


async def test_balance_low_fires_on_each_alert_the_billing_chokepoint_stamps(
    db_session,
    test_user,
    create_subscription,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    subscription = await create_subscription()
    subscription.credit_balance = LOW_BALANCE_THRESHOLD_MINOR - 1
    assert mark_low_balance_alert(subscription)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["balance.low"]
    assert receiver.received[0].json()["data"]["credit_balance_minor"] == LOW_BALANCE_THRESHOLD_MINOR - 1

    subscription.low_balance_notified_at = utcnow() - LOW_BALANCE_ALERT_COOLDOWN - timedelta(seconds=1)
    await db_session.commit()
    assert mark_low_balance_alert(subscription)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["balance.low", "balance.low"]


async def test_a_disabled_endpoint_stops_receiving_deliveries_already_queued_for_it(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    endpoint, _ = await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)
    await fan_out_deliveries(db_session)

    endpoint.status = WebhookEndpointStatusEnum.DISABLED
    await db_session.commit()
    stats = await deliver_due_webhooks(db_session, plain_transport)

    assert receiver.received == []
    assert stats["cancelled"] == 1
    still_pending = (
        (
            await db_session.execute(
                select(WebhookDelivery).where(WebhookDelivery.status == WebhookDeliveryStatusEnum.PENDING)
            )
        )
        .scalars()
        .all()
    )
    assert still_pending == []


async def test_a_replacement_endpoint_is_never_replayed_the_history_it_missed(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    first, _ = await make_endpoint(db_session, test_user.workspace_id, "https://first.example.com/hook")
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)
    await fan_out_deliveries(db_session)

    await db_session.delete(first)
    await db_session.commit()
    assert (await db_session.execute(select(WebhookDelivery))).scalars().all() == []

    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await run_pipeline(db_session, plain_transport)

    assert receiver.received == []


async def test_one_endpoint_with_an_unreadable_secret_never_stalls_the_others(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    broken, _ = await make_endpoint(db_session, test_user.workspace_id, "https://broken.example.com/hook")
    broken.encrypted_secret = b"not-a-valid-ciphertext"
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()

    stats = await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["call.finished"]
    assert stats["delivered"] == 1
    assert stats["retrying"] == 1
    await db_session.refresh(broken)
    assert broken.consecutive_failures == 1


async def test_a_campaign_the_system_paused_reports_why_and_fires_again_on_the_next_pause(
    db_session,
    test_user,
    test_assistant,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    campaign = Campaign(
        name="Обзвон",
        status=CampaignStatusEnum.PAUSED,
        started_at=utcnow(),
        paused_at=utcnow(),
        paused_reason="Нет доступных номеров",
        call_list=[{"phone": "+79990000001"}],
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
    )
    db_session.add(campaign)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    paused = [r.json() for r in receiver.received if r.json()["type"] == "campaign.paused"]
    assert len(paused) == 1
    assert paused[0]["data"]["paused_reason"] == "Нет доступных номеров"
    assert paused[0]["data"]["paused_by_system"] is True

    campaign.paused_at = utcnow()
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    assert len([r for r in receiver.received if r.json()["type"] == "campaign.paused"]) == 2


async def test_a_campaign_a_person_paused_is_not_reported_as_a_system_pause(
    db_session,
    test_user,
    test_assistant,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    campaign = Campaign(
        name="Ручная пауза",
        status=CampaignStatusEnum.PAUSED,
        started_at=utcnow(),
        paused_at=utcnow(),
        paused_reason=None,
        call_list=[],
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
    )
    db_session.add(campaign)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    paused = next(r.json() for r in receiver.received if r.json()["type"] == "campaign.paused")
    assert paused["data"]["paused_by_system"] is False
    assert paused["data"]["paused_reason"] is None


async def test_a_running_campaign_emits_started_once_and_keeps_it_after_it_finishes(
    db_session,
    test_user,
    test_assistant,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    campaign = Campaign(
        name="Живая",
        status=CampaignStatusEnum.RUNNING,
        started_at=utcnow(),
        call_list=[{"phone": "+79990000001"}],
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
    )
    db_session.add(campaign)
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    campaign.status = CampaignStatusEnum.COMPLETED
    campaign.completed_at = utcnow()
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    assert [r.json()["type"] for r in receiver.received] == ["campaign.started", "campaign.finished"]


async def test_a_subscription_falling_past_due_reaches_the_endpoint_with_the_reason(
    db_session,
    test_user,
    create_subscription,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    subscription = await create_subscription()
    assert transition(subscription, SubscriptionStatusEnum.PAST_DUE, "renewal charge declined")
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    changed = [r.json() for r in receiver.received if r.json()["type"] == "subscription.status_changed"]
    assert len(changed) == 1
    assert changed[0]["data"]["status"] == SubscriptionStatusEnum.PAST_DUE.value
    assert changed[0]["data"]["reason"] == "renewal charge declined"


async def test_recovering_from_past_due_delivers_a_second_status_change(
    db_session,
    test_user,
    create_subscription,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    subscription = await create_subscription()
    transition(subscription, SubscriptionStatusEnum.PAST_DUE, "renewal charge declined")
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    transition(subscription, SubscriptionStatusEnum.ACTIVE, "retry succeeded")
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    statuses = [
        r.json()["data"]["status"] for r in receiver.received if r.json()["type"] == "subscription.status_changed"
    ]
    assert statuses == [SubscriptionStatusEnum.PAST_DUE.value, SubscriptionStatusEnum.ACTIVE.value]


async def test_the_claim_is_committed_before_any_http_so_no_lock_is_held_across_the_network(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)
    await fan_out_deliveries(db_session)

    seen_in_flight = []
    original = webhook_service_module._send_one

    async def spy(client, endpoint, secrets_for, event):
        seen_in_flight.append(db_session.in_transaction())
        return await original(client, endpoint, secrets_for, event)

    webhook_service_module._send_one = spy
    try:
        await deliver_due_webhooks(db_session, plain_transport)
    finally:
        webhook_service_module._send_one = original

    assert seen_in_flight == [False]


async def test_a_worker_that_dies_mid_flight_leaves_the_delivery_leased_not_lost(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)
    await fan_out_deliveries(db_session)

    async def die(client, endpoint, secrets_for, event):
        raise RuntimeError("worker died")

    original = webhook_service_module._send_one
    webhook_service_module._send_one = die
    try:
        with pytest.raises(RuntimeError):
            await deliver_due_webhooks(db_session, plain_transport)
    finally:
        webhook_service_module._send_one = original
    await db_session.rollback()

    delivery = (await db_session.execute(select(WebhookDelivery))).scalar_one()
    await db_session.refresh(delivery)
    assert delivery.status == WebhookDeliveryStatusEnum.PENDING
    assert delivery.next_attempt_at > utcnow()
    assert delivery.attempts == 0


async def test_a_terminal_call_that_never_got_an_ended_at_is_still_reported(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.REJECTED, ended_at=None)
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    finished = next(r.json() for r in receiver.received if r.json()["type"] == "call.finished")
    assert finished["data"]["status"] == CallStatusEnum.REJECTED.value
    assert finished["data"]["ended_at"] is None


async def test_a_number_suspended_for_non_payment_is_reported_with_the_reason(
    db_session,
    test_user,
    create_phone_number,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    phone = await create_phone_number()
    assert set_phone_status(phone, PhoneNumberStatusEnum.SUSPENDED, "недостаточно средств для продления")
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)
    await run_pipeline(db_session, plain_transport)

    reported = [r.json() for r in receiver.received if r.json()["type"] == "phone_number.status_changed"]
    assert len(reported) == 1
    assert reported[0]["data"]["status"] == PhoneNumberStatusEnum.SUSPENDED.value
    assert reported[0]["data"]["reason"] == "недостаточно средств для продления"


async def test_an_internal_only_phone_state_never_reaches_a_customer_endpoint(
    db_session,
    test_user,
    create_phone_number,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    phone = await create_phone_number()
    assert set_phone_status(phone, PhoneNumberStatusEnum.POOLED, "номер возвращён в пул")
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    assert [r for r in receiver.received if r.json()["type"] == "phone_number.status_changed"] == []


async def test_setting_the_same_status_twice_is_not_a_change_and_emits_nothing(
    db_session,
    test_user,
    create_phone_number,
    receiver,
    plain_transport,
):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    phone = await create_phone_number()
    set_phone_status(phone, PhoneNumberStatusEnum.SUSPENDED, "первая приостановка")
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    assert not set_phone_status(phone, PhoneNumberStatusEnum.SUSPENDED, "повторно")
    await db_session.commit()
    await run_pipeline(db_session, plain_transport)

    assert len([r for r in receiver.received if r.json()["type"] == "phone_number.status_changed"]) == 1


async def test_a_connection_that_needs_reauth_reaches_the_endpoint(db_session, test_user, receiver, plain_transport):
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    crypto = WebhookService(db_session).crypto
    ciphertext, version = crypto.encrypt_string("token")
    connection = IntegrationConnection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Клиника",
        external_account_id="acct-1",
        external_account_name="Acct",
        auth_type="static_token",
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
        config={},
        status=IntegrationStatusEnum.ACTIVE,
    )
    db_session.add(connection)
    await db_session.commit()
    assert set_connection_status(connection, IntegrationStatusEnum.NEEDS_REAUTH, "провайдер отозвал доступ")
    await db_session.commit()

    await run_pipeline(db_session, plain_transport)

    reported = next(r.json() for r in receiver.received if r.json()["type"] == "integration.status_changed")
    assert reported["data"]["status"] == IntegrationStatusEnum.NEEDS_REAUTH.value
    assert reported["data"]["needs_reauth"] is True
    assert reported["data"]["reason"] == "провайдер отозвал доступ"


async def test_the_lease_outlives_the_worst_case_batch_it_has_to_cover():
    assert webhook_service_module.DELIVERY_LEASE.total_seconds() > (
        webhook_service_module.DELIVERY_BATCH * webhook_service_module.DELIVERY_TIMEOUT_SECONDS
    )


async def test_a_delivery_deleted_mid_flight_does_not_roll_back_the_rest_of_the_batch(
    db_session,
    test_user,
    create_call,
    receiver,
    plain_transport,
):
    doomed, _ = await make_endpoint(db_session, test_user.workspace_id, "https://doomed.example.com/hook")
    await make_endpoint(db_session, test_user.workspace_id, await receiver.start())
    await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.commit()
    await materialize_events(db_session)
    await fan_out_deliveries(db_session)

    original = webhook_service_module._send_one
    deleted = False

    async def delete_then_send(client, endpoint, secrets_for, event):
        nonlocal deleted
        if not deleted:
            deleted = True
            await db_session.execute(delete(WebhookEndpoint).where(WebhookEndpoint.id == doomed.id))
            await db_session.commit()
        return await original(client, endpoint, secrets_for, event)

    webhook_service_module._send_one = delete_then_send
    try:
        stats = await deliver_due_webhooks(db_session, plain_transport)
    finally:
        webhook_service_module._send_one = original

    assert stats["delivered"] == 1
    assert [r.json()["type"] for r in receiver.received] == ["call.finished"]
