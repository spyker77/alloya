import asyncio
import base64
import os
import re
from calendar import monthrange
from contextlib import ExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import grpc
import httpx2
import orjson
import pytest
import time_machine
from aiohttp import web
from aiohttp.test_utils import TestServer
from argon2 import PasswordHasher
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from redis.asyncio import Redis
from redis.asyncio.lock import Lock
from scripts.check_test_environment import UnsafeTestEnvironment, require_test_environment
from scripts.pytest_workers import targets_one_file
from sqlalchemy import Sequence, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema
from taskiq.decor import AsyncTaskiqDecoratedTask
from tenacity import wait_exponential, wait_random_exponential
from yandex.cloud.ai.stt.v3 import stt_service_pb2_grpc
from yandex.cloud.ai.tts.v3 import tts_service_pb2_grpc

import src.infrastructure.db as db_mod
import src.infrastructure.redis as redis_mod
import src.security.password as pw_module
import src.taskiq.tasks.knowledge as knowledge_tasks
from src.ai.agents.call_end_agent import CallEnding, call_end_agent
from src.ai.agents.callback_extract_agent import ExtractedCallback, callback_extract_agent
from src.ai.agents.kb_qualifier_agent import kb_qualifier_agent
from src.ai.agents.reflection_agent import ExcerptTurn
from src.ai.agents.specialty_agent import specialty_agent
from src.ai.agents.team_agent import team_agent
from src.ai.control import ControlOutcome
from src.ai.eou.detector import end_of_utterance_detector
from src.ai.models import VOICE_ANSWER_MODEL
from src.ai.tool_definitions import ToolDefinition
from src.api import live as live_api
from src.config import CONFIG
from src.enums.assistant import BuiltinToolEnum, FirstMessageModeEnum, YandexVoiceEnum
from src.enums.billing import (
    BalanceReasonEnum,
    LegalEntityProfileStatusEnum,
    LegalFormEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
    TaxIdKindEnum,
)
from src.enums.campaign import CallPurposeEnum, CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.enums.integration import (
    IntegrationAuthFieldKindEnum,
    IntegrationAuthTypeEnum,
    IntegrationProviderEnum,
    IntegrationStatusEnum,
)
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    ControlAction,
    ExcerptSpeakerEnum,
    MessageKindEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    SpeakerEnum,
    TelephonyProviderEnum,
)
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import cascade as cascade_module
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import EventDispatcher
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.state import CallState, HangupState
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.db import CONNECT_ARGS, async_session_maker, db_context, engine, get_db
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.factory import create_card_provider, create_payment_provider, create_wire_provider
from src.infrastructure.payments.tbank_business import TBankBusinessProvider
from src.infrastructure.payments.tochka_business import TochkaBusinessProvider
from src.infrastructure.rate_limiter import RateLimitConfig
from src.infrastructure.redis import get_redis, redis_context
from src.infrastructure.speechkit import (
    SPOKEN_LINES,
    SpeechWord,
    StreamingSynthesisUsage,
    SynthesizedSpeech,
    close_speechkit_channels,
    get_ai_studio,
)
from src.infrastructure.storage import close_storage, init_storage, save_file
from src.infrastructure.transcription import TranscriptUpdate
from src.integrations import registry as integration_registry
from src.integrations import token_cache
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationContext,
    IntegrationOutcome,
    ProviderSpec,
)
from src.integrations.crypto import get_default_crypto
from src.integrations.yclients import provider as yclients_provider
from src.main import app
from src.mcp_server import telephony_mcp
from src.models._base import Base
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.balance_entry import BalanceEntry
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, PaymentRefund, Subscription
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.campaign_attestation import CampaignAttestation
from src.models.cost_event import CostEvent
from src.models.financial_archive import FinancialArchive
from src.models.integration import IntegrationConnection
from src.models.knowledge_document import KnowledgeDocument
from src.models.mcp import McpConnection
from src.models.message import Message
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.notifications.registry import CHANNELS as NOTIFICATION_CHANNELS
from src.schemas.assistant import AssistantCreate, AssistantUpdate
from src.schemas.call import AssistantConfig
from src.schemas.team import TeamCreate
from src.security.auth import ActiveWorkspace, AuthContext
from src.security.jwt import create_access_token
from src.services.api_key import APIKeyService
from src.services.assistant import AssistantService
from src.services.billing import capture_call_billing
from src.services.billing_invariants import billing_violations
from src.services.campaign import CONSENT_ATTESTATION_VERSION, contact_digest
from src.services.financial_lock import lock_workspace_subscription
from src.services.fx import FX_REDIS_KEY
from src.services.health import HealthService
from src.services.knowledge_backends import FakeKnowledgeBackend, get_knowledge_backend
from src.services.ledger import apply_balance_delta
from src.services.live import LiveConnectionManager
from src.services.mcp_client import close_mcp_http_clients
from src.services.numbers import (
    AttachedRental,
    AvailableNumber,
    RentalCatalog,
    RentalCategoryUnavailableError,
    RentalQuote,
    RentalRegion,
)
from src.services.payment import PaymentService
from src.services.plan_catalog import reconcile_plan_catalog
from src.services.renewal_settlement import settle_renewal_from_credit
from src.services.subscription_state import hold_until
from src.services.team import TeamService
from src.services.user import UserService
from src.services.workspace import WorkspaceService
from src.taskiq import broker
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow
from tests._bind_typing import install as install_bind_typing
from tests._network_guard import EGRESS, GRPC_CHANNEL_FACTORIES
from tests._transcript import clip_recognizer
from tests._webhook_receiver import Receiver
from tests.billing._money_debt import UNTRIAGED_MONEY_SPECIFICATION_DEBT
from tests.billing._money_world import money_inputs
from tests.e2e.fake_speechkit import FakeSynthesizer
from tests.handlers import _parity, _replay
from tests.handlers._factories import DrivenClock, drain_handlers, make_assistant_config, make_call_handler
from tests.handlers._generation import completion_response

MONEY_TEST_AREAS = re.compile(
    r"^tests/(billing/"
    r"|test_seed_billing\.py"
    r"|taskiq/tasks/test_billing_"
    r"|api/test_(billing|payment|partner|phone|sbp|request_invoice)"
    r"|services/test_(payment|billing|card_renewal|subscription|partner|prepaid|usage|phone|tbank|retention"
    r"|credit|unit_economics|trial|invoice|sbp_settlement|dual_bank_failover|large_payment_receipts|workspace"
    r"|ledger|renewal_settlement))"
)
RETRY_DUE_SLACK = timedelta(minutes=1)
TEST_USD_TO_RUB = 77.0
COLD_DATABASE_MARKER = "cold_database"
COMMITTED_SCHEMA_DDL_LOCK = select(func.pg_advisory_xact_lock(func.hashtext("committed_billing_schema_ddl")))
PAYMENT_REFERENCE_SEQUENCE = Sequence("payment_order_reference_seq", start=1_000_000_000_000)
SEND_EMAIL_CONSUMERS = (
    "src.services.email.send_email",
    "src.notifications.email.channel.send_email",
)


def pytest_configure():
    try:
        require_test_environment()
    except UnsafeTestEnvironment as error:
        raise pytest.UsageError(str(error)) from error


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    if os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS") or not targets_one_file(config.args):
        return None
    return 0


@pytest.fixture(scope="session", autouse=True)
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
def _redis_per_worker_db():
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    db = int(worker[2:]) % 16 if worker.startswith("gw") else 15

    new_url = (
        re.sub(r"/\d+$", f"/{db}", CONFIG.REDIS_URL)
        if re.search(r"/\d+$", CONFIG.REDIS_URL)
        else f"{CONFIG.REDIS_URL.rstrip('/')}/{db}"
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.config.CONFIG.REDIS_URL", new_url)
        redis_mod._redis_pool = None
        yield
        redis_mod._redis_pool = None


@pytest.fixture(scope="session", autouse=True)
async def _isolate_taskiq_queue():
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(broker, "queue_name", "taskiq:tests")
        yield
    client = Redis.from_url(CONFIG.REDIS_URL)
    try:
        await client.delete("taskiq:tests")
    finally:
        await client.aclose()


@pytest.fixture(scope="session", autouse=True)
def fast_password_hashing():
    pw_module.ph = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture(scope="session", autouse=True)
async def setup_storage():
    await init_storage()
    yield
    await close_storage()


@pytest.fixture(scope="session", autouse=True)
def enforce_bind_typing():
    install_bind_typing(engine)


@pytest.fixture(scope="session", autouse=True)
async def setup_plan_catalog():
    await reconcile_plan_catalog()


@pytest.fixture(autouse=True)
def _block_network_egress(request, monkeypatch):
    if request.node.get_closest_marker("e2e") is not None:
        yield []
        return
    EGRESS.install()
    for name in GRPC_CHANNEL_FACTORIES:
        monkeypatch.setattr(grpc.aio, name, EGRESS.guarded_channel_factory(getattr(grpc.aio, name)))
    with EGRESS.refusing() as refused:
        yield refused
    assert list(dict.fromkeys(refused)) == []


@pytest.fixture(autouse=True)
async def _seed_fx_rate():
    payload = orjson.dumps({"rate": TEST_USD_TO_RUB, "source": "test", "fetched_at": utcnow().isoformat()})
    async with redis_context() as redis:
        await redis.set(FX_REDIS_KEY, payload)
    yield


@pytest.fixture(autouse=True)
async def _clear_phone_number_caches():
    async with redis_context() as redis:
        async for key in redis.scan_iter(match="phone:rental:*"):
            await redis.delete(key)
        async for key in redis.scan_iter(match="phone:call_signature:*"):
            await redis.delete(key)
    yield


@pytest.fixture(autouse=True)
async def _clear_integration_token_cache():
    async with redis_context() as redis:
        async for key in redis.scan_iter(match="integration:*:token:*"):
            await redis.delete(key)
    yield


@pytest.fixture(autouse=True)
def _clear_ai_studio_cache():
    get_ai_studio.cache_clear()
    yield
    get_ai_studio.cache_clear()


@pytest.fixture(autouse=True)
def _clear_spoken_line_cache():
    SPOKEN_LINES.clear()
    yield
    SPOKEN_LINES.clear()


@pytest.fixture(autouse=True)
async def _close_speechkit_channels():
    yield
    await close_speechkit_channels()


@pytest.fixture(autouse=True)
def _reset_fake_knowledge_backend():
    FakeKnowledgeBackend.reset()
    yield


@pytest.fixture(autouse=True)
def _zero_tenacity_backoff(monkeypatch):
    monkeypatch.setattr(wait_exponential, "__call__", lambda *_: 0.0)
    monkeypatch.setattr(wait_random_exponential, "__call__", lambda *_: 0.0)


@pytest.fixture(autouse=True)
def _control_plane_provider_seams(monkeypatch):
    monkeypatch.setattr(team_agent, "model", TestModel(call_tools=[], custom_output_args={"target_index": 0}))
    monkeypatch.setattr(
        call_end_agent,
        "run",
        AsyncMock(
            return_value=SimpleNamespace(
                output=CallEnding(question_pending=False, caller_closes=True),
                usage=RunUsage(),
            )
        ),
    )
    monkeypatch.setattr(control_plane_module, "transcribe_clip", clip_recognizer(()))


@pytest.fixture(autouse=True)
def _offline_agent_model_seams(request, monkeypatch):
    if request.node.get_closest_marker("e2e") is not None:
        return
    monkeypatch.setattr(
        specialty_agent,
        "model",
        TestModel(call_tools=[], custom_output_args={"specialty": "Запись на приём"}),
    )
    monkeypatch.setattr(kb_qualifier_agent, "model", TestModel(call_tools=[], custom_output_args={"links": []}))


@pytest.fixture(autouse=True)
async def _close_mcp_http_clients():
    yield
    await close_mcp_http_clients()


@pytest.fixture(autouse=True)
async def _override_db(db_session, monkeypatch):

    @asynccontextmanager
    async def _test_session():
        yield db_session

    monkeypatch.setattr("src.infrastructure.db.async_session_maker", _test_session)

    async def _dep_override():
        yield db_session

    app.dependency_overrides[get_db] = _dep_override
    yield
    app.dependency_overrides.pop(get_db, None)


def _scores_money_specification(request):
    return (
        MONEY_TEST_AREAS.match(request.node.nodeid) is not None
        and request.node.get_closest_marker("breaks_money_specification") is None
        and request.node.nodeid not in UNTRIAGED_MONEY_SPECIFICATION_DEBT
    )


async def _assert_money_specification(db_session, before):
    rows = (await db_session.execute(select(Subscription.id, Subscription.workspace_id))).all()
    workspace_ids = sorted({row.workspace_id for row in rows if row.id not in before})
    broken = [
        f"{workspace_id} {violation.invariant}: {violation.detail}"
        for workspace_id in workspace_ids
        for violation in await billing_violations(db_session, workspace_id)
    ]

    assert broken == []


@pytest.fixture(autouse=True)
async def _money_specification_holds(request, db_session):
    scored = _scores_money_specification(request)
    before = set((await db_session.execute(select(Subscription.id))).scalars().all()) if scored else set()
    yield
    if scored:
        await _assert_money_specification(db_session, before)


@asynccontextmanager
async def _connection_source(request):
    if request.node.get_closest_marker(COLD_DATABASE_MARKER) is None:
        yield engine
        return
    cold_engine = create_async_engine(CONFIG.DATABASE_URL, poolclass=NullPool, connect_args=CONNECT_ARGS)
    install_bind_typing(cold_engine)
    try:
        yield cold_engine
    finally:
        await cold_engine.dispose()


@pytest.fixture
async def db_connection(request):
    async with _connection_source(request) as source, source.connect() as connection:
        await connection.begin()
        try:
            yield connection
        finally:
            await connection.rollback()


def rolled_back_session(connection) -> AsyncSession:
    return AsyncSession(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )


@pytest.fixture
async def db_session(db_connection):
    async with rolled_back_session(db_connection) as session:
        yield session


@pytest.fixture
async def fresh_session_db(_override_db, db_connection, monkeypatch):
    @asynccontextmanager
    async def _fresh_session():
        async with rolled_back_session(db_connection) as session:
            yield session

    monkeypatch.setattr("src.infrastructure.db.async_session_maker", _fresh_session)
    yield


def committed_schema_name() -> str:
    return f"billing_{os.environ.get('PYTEST_XDIST_WORKER', 'master')}"


async def empty_committed_schema(admin_engine, schema: str) -> None:
    tables = ", ".join(f'"{schema}"."{table.name}"' for table in Base.metadata.sorted_tables)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
        await connection.execute(text(f'ALTER SEQUENCE "{schema}"."{PAYMENT_REFERENCE_SEQUENCE.name}" RESTART'))


@pytest.fixture(scope="session")
async def committed_billing_schema():
    schema = committed_schema_name()
    admin_engine = create_async_engine(
        CONFIG.DATABASE_URL,
        poolclass=NullPool,
        connect_args=CONNECT_ARGS | {"server_settings": {"search_path": schema}},
    )
    install_bind_typing(admin_engine)
    try:
        async with admin_engine.begin() as connection:
            await connection.execute(COMMITTED_SCHEMA_DDL_LOCK)
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
            await connection.execute(CreateSchema(schema))
            await connection.run_sync(Base.metadata.create_all)
            await connection.run_sync(PAYMENT_REFERENCE_SEQUENCE.create)
        yield schema, admin_engine
    finally:
        async with admin_engine.begin() as connection:
            await connection.execute(COMMITTED_SCHEMA_DDL_LOCK)
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        await admin_engine.dispose()


@pytest.fixture
async def committed_billing_database(_override_db, request, committed_billing_schema):
    schema, admin_engine = committed_billing_schema
    isolated_engine = create_async_engine(
        CONFIG.DATABASE_URL,
        connect_args=CONNECT_ARGS | {"server_settings": {"search_path": schema}},
        **getattr(request, "param", {"poolclass": NullPool}),
    )
    install_bind_typing(isolated_engine)
    previous_bind = async_session_maker.kw["bind"]
    try:
        async_session_maker.configure(bind=isolated_engine)
        with pytest.MonkeyPatch.context() as overrides:
            overrides.setattr("src.infrastructure.db.async_session_maker", async_session_maker)
            overrides.delitem(app.dependency_overrides, get_db)
            yield isolated_engine
    finally:
        async_session_maker.configure(bind=previous_bind)
        await isolated_engine.dispose()
        await empty_committed_schema(admin_engine, schema)


@pytest.fixture
async def committed_money_simulation(committed_billing_database, request):
    await reconcile_plan_catalog()
    async with (
        committed_billing_database.connect() as connection,
        async_session_maker(bind=connection) as session,
    ):
        with pytest.MonkeyPatch.context() as overrides:

            async def database():
                yield session

            overrides.setattr("src.infrastructure.db.async_session_maker", asynccontextmanager(database))
            overrides.setitem(app.dependency_overrides, get_db, database)

            async def seed(count: int):
                users, plans = await money_inputs(
                    partial(_create_test_user, session),
                    partial(_create_billing_plan, session),
                    count,
                )
                return session, users, plans

            try:
                yield seed
            finally:
                if _scores_money_specification(request):
                    await _assert_money_specification(session, set())


@dataclass
class CommittedBillingWorld:
    workspace_id: UUID
    plan_id: UUID
    subscription_id: UUID

    async def add_completed_call(self, duration: int) -> UUID:
        async with async_session_maker() as session:
            call = Call(
                direction=CallDirectionEnum.OUTGOING,
                called_number="+1234567890",
                outgoing_number="+0987654321",
                status=CallStatusEnum.COMPLETED,
                workspace_id=self.workspace_id,
                currency=CurrencyEnum.RUB,
                duration=duration,
            )
            session.add(call)
            await capture_call_billing(session, call)
            await session.commit()
            return call.id

    async def subscription(self) -> Subscription:
        async with async_session_maker() as session:
            result = await session.execute(select(Subscription).where(Subscription.id == self.subscription_id))
            return result.scalar_one()

    async def cost_events(self) -> list[CostEvent]:
        async with async_session_maker() as session:
            result = await session.execute(select(CostEvent).where(CostEvent.workspace_id == self.workspace_id))
            return list(result.scalars().all())


@pytest.fixture
async def committed_billing_world(committed_billing_database):
    now = utcnow()
    anchor_day = now.day
    async with async_session_maker() as session:
        plan = BillingPlan(
            name="Race",
            slug=f"race-{uuid4().hex[:8]}",
            tier="race",
            monthly_price=990_000,
            currency=CurrencyEnum.RUB,
            included_minutes=1_000,
            price_per_extra_minute=1_200,
            is_active=False,
            sort_order=99,
        )
        workspace = Workspace(name="Race", slug=f"race-{uuid4().hex[:12]}")
        session.add_all([plan, workspace])
        await session.flush()
        subscription = Subscription(
            workspace_id=workspace.id,
            plan_id=plan.id,
            status=SubscriptionStatusEnum.ACTIVE,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            billing_anchor_day=anchor_day,
            current_period_start=now,
            current_period_end=next_billing_date(anchor_day, now),
            usage_cycle_start=now,
            credit_balance=10_000_000,
        )
        session.add(subscription)
        await session.flush()
        session.add(
            BalanceEntry(
                workspace_id=workspace.id,
                subscription_id=subscription.id,
                delta_minor=subscription.credit_balance,
                balance_after=subscription.credit_balance,
                reason=BalanceReasonEnum.TOPUP,
                currency=CurrencyEnum.RUB,
            )
        )
        await session.commit()
        world = CommittedBillingWorld(workspace.id, plan.id, subscription.id)

    yield world


@pytest.fixture
async def committed_billing_assistant(committed_billing_world, assistant_create_factory):
    payload = assistant_create_factory()
    async with async_session_maker() as session:
        assistant = Assistant(
            workspace_id=committed_billing_world.workspace_id,
            **payload.model_dump(exclude={"knowledge_document_ids"}),
        )
        session.add(assistant)
        await session.commit()
        return assistant


@pytest.fixture
async def committed_assistant_documents(committed_billing_assistant):
    workspace_id = committed_billing_assistant.workspace_id
    async with async_session_maker() as session:
        documents = [
            KnowledgeDocument(
                workspace_id=workspace_id,
                filename=f"assistant-update-{index}.txt",
                original_filename=f"assistant-update-{index}.txt",
                content_type="text/plain",
                file_size=10,
                storage_key=f"synthetic/assistant-update/{workspace_id}/{index}.txt",
                status=KnowledgeDocumentStatusEnum.READY,
            )
            for index in range(2)
        ]
        session.add_all(documents)
        await session.commit()
        return documents


@pytest.fixture
def assistant_update_provider_mocks(monkeypatch):
    attach = AsyncMock()
    monkeypatch.setattr("src.services.assistant.attach_documents_to_assistant_task.kiq", attach)
    return attach


@pytest.fixture
async def committed_learning_calls(committed_billing_assistant):
    assistant = committed_billing_assistant
    transcript = [
        ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Не поняла вопрос, объясните иначе"),
        ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Я уже спросила, отвечайте на вопрос"),
    ]
    async with async_session_maker() as session:
        row = await session.get(Assistant, assistant.id)
        row.self_improve_enabled = True
        row.system_prompt = "Помоги собеседнику записаться"
        calls = []
        for _ in range(4):
            call = Call(
                workspace_id=assistant.workspace_id,
                assistant_id=assistant.id,
                called_number="+79991234567",
                outgoing_number="+79997654321",
            )
            session.add(call)
            await session.flush()
            session.add_all(
                Message(
                    call_id=call.id,
                    speaker=SpeakerEnum(turn.speaker.value),
                    content=turn.text,
                    kind=MessageKindEnum.SPEECH,
                    sequence=index,
                )
                for index, turn in enumerate(transcript)
            )
            calls.append(call)
        await session.commit()
    return calls, transcript


@pytest.fixture
async def redis_client():
    async for redis in get_redis():
        yield redis


@pytest.fixture
async def test_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as ac:
        yield ac


@pytest.fixture
async def root_test_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest.fixture
def health_check_state(monkeypatch):
    state = {"database": True, "redis": True, "storage": True}

    async def fake_db(self) -> bool:
        return state["database"]

    async def fake_redis(self) -> bool:
        return state["redis"]

    async def fake_storage(self) -> bool:
        return state["storage"]

    monkeypatch.setattr(HealthService, "check_database", fake_db)
    monkeypatch.setattr(HealthService, "check_redis", fake_redis)
    monkeypatch.setattr(HealthService, "check_storage", fake_storage)
    return state


@dataclass
class TestUser:
    user: User
    workspace_id: UUID
    role: WorkspaceRoleEnum
    password: str

    def as_auth_context(self):
        return AuthContext(user=self.user, workspace=ActiveWorkspace(self.workspace_id, self.role))


async def _create_test_user(db_session, **kwargs) -> TestUser:
    user_service = UserService(db_session)
    user_data = {"email": f"test-{uuid4()}@example.com", "password": "testpassword123"}
    user_data.update(kwargs)

    password = user_data.pop("password")
    user = await user_service.create_user(email=user_data.get("email"), password=password)
    membership = user.memberships[0]
    workspace_id, role = membership.workspace_id, membership.role

    if "is_active" in kwargs:
        await user_service.update_user_fields(user, is_active=kwargs["is_active"])

    if kwargs.get("email_verified", True):
        await user_service.update_user_fields(user, email_verified_at=utcnow())

    if "workspace_role" in kwargs:
        workspace_service = WorkspaceService(db_session)
        updated = await workspace_service.update_user_role(workspace_id, user.id, kwargs["workspace_role"])
        assert updated is not None
        role = kwargs["workspace_role"]

    return TestUser(user=user, workspace_id=workspace_id, role=role, password=password)


@pytest.fixture
def create_test_user(db_session):
    return partial(_create_test_user, db_session)


@pytest.fixture
async def test_user(create_test_user) -> TestUser:
    return await create_test_user()


@pytest.fixture
async def add_user_to_workspace(db_session):
    async def _move(test_user: TestUser, workspace_id: UUID, role: WorkspaceRoleEnum) -> TestUser:
        existing = await db_session.execute(
            select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == test_user.user.id)
        )
        old_workspace_ids = list(existing.scalars().all())
        await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == test_user.user.id))
        await db_session.flush()

        for old_ws_id in old_workspace_ids:
            remaining = await db_session.execute(
                select(WorkspaceMembership).where(WorkspaceMembership.workspace_id == old_ws_id)
            )
            if remaining.scalar_one_or_none() is None:
                await db_session.execute(delete(Workspace).where(Workspace.id == old_ws_id))

        db_session.add(
            WorkspaceMembership(user_id=test_user.user.id, workspace_id=workspace_id, role=role, joined_at=utcnow())
        )
        await db_session.commit()
        await db_session.refresh(test_user.user, attribute_names=["memberships"])
        return TestUser(user=test_user.user, workspace_id=workspace_id, role=role, password=test_user.password)

    return _move


@pytest.fixture
async def member_in_workspace(create_test_user, add_user_to_workspace):
    async def _create(workspace_id: UUID, role: WorkspaceRoleEnum) -> TestUser:
        return await add_user_to_workspace(await create_test_user(), workspace_id, role)

    return _create


@pytest.fixture
def auth_headers_for():
    def _build(tu: TestUser) -> dict[str, str]:
        return {"Authorization": f"Bearer {create_access_token(tu.user.id, tu.workspace_id)}"}

    return _build


@pytest.fixture
async def auth_headers(test_user: TestUser, auth_headers_for):
    return auth_headers_for(test_user)


@pytest.fixture
async def create_auth_headers(create_test_user, auth_headers_for):
    async def _create(**kwargs):
        return auth_headers_for(await create_test_user(**kwargs))

    return _create


@pytest.fixture
async def api_key_headers(db_session, redis_client, test_user: TestUser):
    _key, plain_key = await APIKeyService(db_session, redis_client).create_api_key(
        test_user.workspace_id, "boundary", test_user.user.id
    )
    await db_session.commit()
    return {"X-API-Key": plain_key}


@pytest.fixture
async def admin_api_key_headers(db_session, redis_client, test_user: TestUser):
    _key, plain_key = await APIKeyService(db_session, redis_client).create_api_key(
        test_user.workspace_id,
        "boundary-admin",
        test_user.user.id,
        role=WorkspaceRoleEnum.ADMIN,
    )
    await db_session.commit()
    return {"X-API-Key": plain_key}


@pytest.fixture
async def refresh_cookie(test_client, test_user: TestUser):
    response = await test_client.post(
        "/auth/login",
        json={
            "email": test_user.user.email,
            "password": "testpassword123",
        },
    )
    assert response.status_code == 200
    cookie = response.cookies.get("refresh_token")
    assert cookie is not None
    return cookie


async def active_session_for(db, call_id):
    result = await db.execute(
        select(CallSession).where(
            CallSession.call_id == call_id,
            CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
        )
    )
    return result.scalar_one_or_none()


def _assistant_defaults(**overrides) -> dict:
    data = {
        "name": f"Assistant {uuid4()}",
        "system_prompt": "You are a helpful AI assistant with full context.",
        "voice": YandexVoiceEnum.SOFIA.value,
        "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
        "recording_enabled": True,
        "recording_consent_message": "This call is being recorded for quality assurance.",
    }
    data.update(overrides)
    return data


@pytest.fixture
def assistant_payload():
    return _assistant_defaults


@pytest.fixture
def assistant_create_factory():
    def _factory(**overrides):
        return AssistantCreate(**_assistant_defaults(**overrides))

    return _factory


@pytest.fixture
def assistant_config_factory(test_user):
    def _factory(**overrides):
        data = {
            "workspace_id": test_user.workspace_id,
            "name": "Test Assistant",
            "system_prompt": "You are a helpful assistant.",
            "raw_system_prompt": "You are a helpful assistant.",
            "voice": YandexVoiceEnum.SOFIA,
            "enabled_builtin_tools": [],
            "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST,
        }
        data.update(overrides)
        return AssistantConfig(**data)

    return _factory


@pytest.fixture
async def create_assistant(db_session, test_user, assistant_create_factory):
    async def _create(owner=None, **overrides):
        assistant_service = AssistantService(db_session)
        payload = assistant_create_factory(**overrides)
        target_user = owner or test_user
        return await assistant_service.create_assistant(payload, target_user.workspace_id)

    return _create


@pytest.fixture
async def test_assistant(create_assistant):
    return await create_assistant()


@pytest.fixture
async def create_team(db_session, test_user):
    async def _create(owner=None, member_ids=None, **overrides):
        target_user = owner or test_user
        data = {"name": "Test Team", "member_ids": member_ids or []}
        data.update(overrides)
        return await TeamService(db_session).create_team(TeamCreate(**data), target_user.workspace_id)

    return _create


@pytest.fixture
async def capability_connections(
    db_session,
    test_user,
    create_test_user,
    integration_crypto_keys,
    assistant_update_provider_mocks,
):
    other_user = await create_test_user()
    ciphertext, version = get_default_crypto().encrypt({})
    native = IntegrationConnection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.BITRIX24,
        display_name="CRM",
        external_account_id="capabilities-crm",
        auth_type=IntegrationAuthTypeEnum.WEBHOOK_URL,
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
        status=IntegrationStatusEnum.ACTIVE,
        config={},
    )
    servers = [
        McpConnection(
            workspace_id=owner.workspace_id,
            display_name=label,
            server_url=f"https://{label}.example.com/mcp",
            transport=McpTransportEnum.STREAMABLE_HTTP,
            auth_type=McpAuthTypeEnum.NONE,
            encrypted_credentials=ciphertext,
            encryption_key_version=version,
        )
        for owner, label in ((test_user, "mine"), (other_user, "foreign"))
    ]
    db_session.add_all([native, *servers])
    await db_session.commit()
    return servers[0], other_user


@pytest.fixture
async def create_call(db_session, test_user):
    async def _create(owner=None, with_recording=False, **overrides):
        target_user = owner or test_user
        data = {
            "direction": CallDirectionEnum.OUTGOING,
            "called_number": "+70001234567",
            "outgoing_number": "+70007654321",
            "status": CallStatusEnum.COMPLETED,
            "workspace_id": target_user.workspace_id,
            "currency": CurrencyEnum.RUB,
            "duration": 60,
            "assistant_config": {
                "workspace_id": str(target_user.workspace_id),
                "name": "Test Assistant",
                "voice": YandexVoiceEnum.SOFIA.value,
                "system_prompt": "You are a helpful assistant.",
                "raw_system_prompt": "You are a helpful assistant.",
            },
        }
        data.update(overrides)
        call = Call(**data)
        db_session.add(call)
        await db_session.commit()

        if with_recording:
            recording_key = f"{call.id}.mp3"
            recording_data = (Path(__file__).parent / "test-audio.mp3").read_bytes()
            await save_file(recording_key, recording_data, content_type="audio/mpeg")
            call.recording_key = recording_key
            await db_session.commit()

        return call

    return _create


@pytest.fixture
async def create_billable_call(db_session, create_call):
    async def _create(duration: int) -> Call:
        call = await create_call(status=CallStatusEnum.PROCESSING, duration=duration)
        await capture_call_billing(db_session, call)
        await db_session.commit()
        return call

    return _create


@pytest.fixture
async def test_call(create_call):
    return await create_call(with_recording=True)


@pytest.fixture
async def calls_with_data(create_call, test_assistant):
    call_specs = [
        {
            "status": CallStatusEnum.COMPLETED,
            "duration": 120,
            "billed_cost": 50,
            "sentiment": SentimentEnum.POSITIVE,
            "sentiment_score": 0.8,
        },
        {
            "status": CallStatusEnum.COMPLETED,
            "duration": 150,
            "billed_cost": 60,
            "sentiment": SentimentEnum.NEUTRAL,
            "sentiment_score": 0.0,
        },
        {
            "status": CallStatusEnum.COMPLETED,
            "duration": 180,
            "billed_cost": 70,
            "sentiment": SentimentEnum.NEGATIVE,
            "sentiment_score": -0.5,
        },
        {"status": CallStatusEnum.ERROR, "duration": 0, "billed_cost": 0, "sentiment": None, "sentiment_score": None},
        {"status": CallStatusEnum.ERROR, "duration": 0, "billed_cost": 0, "sentiment": None, "sentiment_score": None},
    ]
    calls = []
    for i, spec in enumerate(call_specs):
        call = await create_call(called_number=f"+7000123456{i}", assistant_id=test_assistant.id, **spec)
        calls.append(call)
    return calls


@pytest.fixture
async def create_call_session(db_session):
    async def _create(call_id, phone_number_id, workspace_id, **overrides):
        data = {
            "call_id": call_id,
            "phone_number_id": phone_number_id,
            "workspace_id": workspace_id,
            "status": CallSessionStatusEnum.ACTIVE,
        }
        data.update(overrides)
        session = CallSession(**data)
        db_session.add(session)
        await db_session.flush()
        return session

    return _create


@pytest.fixture
async def create_message(db_session):
    async def _create(call_id, speaker="assistant", content="Test message", sequence=0, **overrides):
        data = {
            "call_id": call_id,
            "speaker": speaker,
            "content": content,
            "sequence": sequence,
        }
        data.update(overrides)
        msg = Message(**data)
        db_session.add(msg)
        await db_session.flush()
        return msg

    return _create


@pytest.fixture
async def live_manager():
    manager = LiveConnectionManager()
    await manager.start()
    yield manager
    await manager.stop()


@pytest.fixture
def mock_websocket():
    async def _block_forever():
        await asyncio.Event().wait()

    ws = AsyncMock()
    ws.scope = {"subprotocols": []}
    ws.send_json = AsyncMock()
    ws.close = AsyncMock()
    ws.accept = AsyncMock()
    ws.receive = AsyncMock(side_effect=_block_forever)
    return ws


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

        monkeypatch.setattr(live_api, "db_context", database)
        monkeypatch.setattr(live_api, "redis_context", redis)
        app = FastAPI()
        app.include_router(live_api.router, prefix="/api")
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
    monkeypatch.setattr(live_api, "db_context", database)
    monkeypatch.setattr(live_api, "cancel_pending_call", cancel)
    app = FastAPI()
    app.include_router(live_api.router, prefix="/api")
    return SimpleNamespace(app=app, execute=execute, cancel=cancel, call=call)


@pytest.fixture
async def create_campaign(db_session, test_user, create_assistant):
    async def _create(owner=None, attested: bool = False, **overrides):
        target_user = owner or test_user
        assistant = overrides.pop("assistant", None) or await create_assistant(owner=target_user)

        data = {
            "name": f"Test Campaign {uuid4()}",
            "description": "Test campaign description",
            "assistant_id": assistant.id,
            "workspace_id": target_user.workspace_id,
            "created_by_id": target_user.user.id,
            "schedule_type": ScheduleTypeEnum.IMMEDIATE,
            "call_list": [{"phone": "+1234567890", "name": "Test Contact"}],
            "status": CampaignStatusEnum.DRAFT,
        }
        data.update(overrides)

        campaign = Campaign(**data)
        db_session.add(campaign)
        await db_session.commit()

        if attested:
            db_session.add(
                CampaignAttestation(
                    campaign_id=campaign.id,
                    workspace_id=campaign.workspace_id,
                    attested_by_id=target_user.user.id,
                    text_version=CONSENT_ATTESTATION_VERSION,
                    call_purpose=CallPurposeEnum.INFORMING,
                    contact_count=len(campaign.call_list or []),
                    contact_digest=contact_digest(campaign.call_list),
                )
            )
            await db_session.commit()
        return campaign

    return _create


@pytest.fixture
async def attest_campaign(test_client, auth_headers):

    async def _attest(campaign_id, call_purpose: str = "informing"):
        response = await test_client.post(
            f"/campaigns/{campaign_id}/attest",
            params={"call_purpose": call_purpose},
            headers=auth_headers,
        )
        assert response.status_code == 201
        return response.json()

    return _attest


@pytest.fixture
async def test_campaign(create_campaign):
    return await create_campaign()


async def _create_billing_plan(db_session, **overrides):
    data = {
        "name": "Sprout",
        "slug": f"sprout-{uuid4().hex[:8]}",
        "tier": "sprout",
        "monthly_price": 990_000,
        "currency": CurrencyEnum.RUB,
        "included_minutes": 1_000,
        "price_per_extra_minute": 1_200,
        "is_active": True,
        "sort_order": 0,
    }
    data.update(overrides)
    plan = BillingPlan(**data)
    db_session.add(plan)
    await db_session.flush()
    return plan


@pytest.fixture
def create_billing_plan(db_session):
    return partial(_create_billing_plan, db_session)


@pytest.fixture
async def test_billing_plan(create_billing_plan):
    return await create_billing_plan()


@pytest.fixture
async def cheaper_plan(create_billing_plan):
    return await create_billing_plan(slug="scheduled-down", monthly_price=100_000)


@pytest.fixture
async def pricier_plan(create_billing_plan):
    return await create_billing_plan(slug="scheduled-up", monthly_price=300_000)


def _period_start_before(end, anchor_day):
    if end.month > 1:
        year, month = end.year, end.month - 1
    else:
        year, month = end.year - 1, 12
    return end.replace(year=year, month=month, day=min(anchor_day, monthrange(year, month)[1]))


@pytest.fixture
async def create_subscription(db_session, test_user, test_billing_plan):

    async def _create(owner=None, plan=None, **overrides):
        target_user = owner or test_user
        target_plan = plan or test_billing_plan
        now = utcnow()

        existing_q = await db_session.execute(
            select(Subscription).where(Subscription.workspace_id == target_user.workspace_id)
        )
        for existing in existing_q.scalars().all():
            await db_session.delete(existing)
        await db_session.flush()

        anchor_day = now.day
        data = {
            "workspace_id": target_user.workspace_id,
            "plan_id": target_plan.id,
            "status": SubscriptionStatusEnum.ACTIVE,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "billing_anchor_day": anchor_day,
            "current_period_start": now,
            "current_period_end": next_billing_date(anchor_day, now),
        }
        data.update(overrides)
        if "current_period_start" in overrides and "billing_anchor_day" not in overrides:
            data["billing_anchor_day"] = data["current_period_start"].day
        if (
            "current_period_end" in overrides
            and "current_period_start" not in overrides
            and data["current_period_end"] is not None
        ):
            data["billing_anchor_day"] = overrides.get("billing_anchor_day", data["current_period_end"].day)
            data["current_period_start"] = _period_start_before(data["current_period_end"], data["billing_anchor_day"])
        if data["status"] == SubscriptionStatusEnum.TRIALING:
            if "payment_provider" not in overrides:
                data["payment_provider"] = None
            if "current_period_end" not in overrides:
                data["current_period_end"] = None
        data.setdefault("usage_cycle_start", data["current_period_start"])
        sub = Subscription(**data)
        if sub.status is SubscriptionStatusEnum.PAST_DUE and "next_retry_at" not in overrides:
            hold_until(sub, now - RETRY_DUE_SLACK)
        db_session.add(sub)
        await db_session.flush()
        return sub

    return _create


@pytest.fixture
async def create_payment(db_session, test_user):
    async def _create(owner=None, **overrides):
        target_user = owner or test_user
        data = {
            "workspace_id": target_user.workspace_id,
            "amount": 990_000,
            "currency": CurrencyEnum.RUB,
            "status": PaymentStatusEnum.PENDING,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "description": "Test payment",
        }
        data.update(overrides)
        payment = Payment(**data)
        db_session.add(payment)
        await db_session.flush()
        if payment.refunded_amount:
            db_session.add(
                PaymentRefund(
                    payment_id=payment.id,
                    amount_minor=payment.refunded_amount,
                    provider_refund_id=f"seeded-{payment.id}",
                )
            )
            await db_session.flush()
        return payment

    return _create


@pytest.fixture
def hold_payment_for_review(db_session):
    async def _hold(payment: Payment, amount: int, currency: str) -> Payment:
        await PaymentService(db_session).process_payment_webhook(
            WebhookEvent(
                event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                provider_transaction_id=f"cp-txn-{payment.id}",
                amount=amount,
                currency=currency,
                metadata={"payment_id": str(payment.id)},
            ),
            payment.payment_provider,
        )
        return (
            await db_session.execute(
                select(Payment).where(Payment.id == payment.id).execution_options(populate_existing=True)
            )
        ).scalar_one()

    return _hold


@pytest.fixture
async def create_legal_entity_profile(db_session, test_user):
    async def _create(owner=None, **overrides) -> LegalEntityProfile:
        target_user = owner or test_user
        data = {
            "workspace_id": target_user.workspace_id,
            "legal_form": LegalFormEnum.RU_LLC,
            "entity_name": "ООО Тест",
            "tax_id": "7712345678",
            "tax_id_kind": TaxIdKindEnum.INN_RU_ORG,
            "kpp": "770101001",
            "legal_address": "г. Санкт-Петербург, ул. Тестовая, д. 1",
            "contact_email": "bills@test.ru",
            "status": LegalEntityProfileStatusEnum.DRAFT,
        }
        data.update(overrides)
        profile = LegalEntityProfile(**data)
        db_session.add(profile)
        await db_session.flush()
        return profile

    return _create


@pytest.fixture
async def prepaid_usage_world(committed_billing_world, request):
    world = committed_billing_world
    with time_machine.travel(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False):
        async with db_context() as db:
            sub = await lock_workspace_subscription(db, world.workspace_id)
            sub.plan.included_minutes = 10_000
            sub.plan.monthly_price = 9_990_000
            sub.plan.is_active = True
            sub.billing_anchor_day = 9
            aligned = getattr(request, "param", False)
            sub.usage_anchor_day = 9 if aligned else 1
            sub.current_period_start = datetime(2026, 8, 9, tzinfo=UTC)
            sub.current_period_end = datetime(2026, 9, 9, tzinfo=UTC)
            sub.usage_cycle_start = datetime(2026, 8, 9, tzinfo=UTC) if aligned else datetime(2026, 9, 1, tzinfo=UTC)
            sub.cycle_bundle_seconds_used = 203_940
            cheap = BillingPlan(
                name="Downgrade",
                slug=f"downgrade-{uuid4().hex}",
                tier="test",
                monthly_price=990_000,
                currency=sub.plan.currency,
                included_minutes=1_000,
                price_per_extra_minute=1_800,
                is_active=True,
                sort_order=99,
            )
            db.add(cheap)
            await apply_balance_delta(db, sub, -250, BalanceReasonEnum.PHONE_RENTAL)
            await settle_renewal_from_credit(db, sub, cheap, cheap.monthly_price)
            await db.commit()
            assert sub.previous_plan_id == world.plan_id
            assert sub.cycle_bundle_seconds_used == 203_940
            assert sub.cycle_debit_minor == 250
    return world


@pytest.fixture
async def purchase_world(committed_billing_world):
    world = committed_billing_world
    async with async_session_maker() as db:
        plan = await db.get(BillingPlan, world.plan_id)
        plan.is_active = True
        subscription = await db.get(Subscription, world.subscription_id)
        subscription.status = SubscriptionStatusEnum.CANCELLED
        db.add(
            LegalEntityProfile(
                workspace_id=world.workspace_id,
                legal_form=LegalFormEnum.RU_LLC,
                entity_name="ООО Purchase",
                tax_id="7712345678",
                tax_id_kind=TaxIdKindEnum.INN_RU_ORG,
                legal_address="Москва",
                contact_email="billing@example.com",
            )
        )
        await db.commit()
    yield world
    async with async_session_maker() as db:
        await db.execute(delete(FinancialArchive).where(FinancialArchive.workspace_id == world.workspace_id))
        await db.commit()


@pytest.fixture
def tbank_config(monkeypatch):
    def _apply(token: str = "tbk_test_token", webhook_user: str = "wh_user", webhook_password: str = "wh_pass") -> None:
        monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_API_TOKEN", token)
        monkeypatch.setattr("src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_API_TOKEN", token)
        monkeypatch.setattr(
            "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_BASE_URL",
            "https://business.tbank.ru/openapi/api",
        )
        monkeypatch.setattr(
            "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER", "40802810500000000001"
        )
        monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER", "40802810500000000001")
        monkeypatch.setattr(
            "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_WEBHOOK_USER", webhook_user
        )
        monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_WEBHOOK_USER", webhook_user)
        monkeypatch.setattr(
            "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_WEBHOOK_PASSWORD", webhook_password
        )
        monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_WEBHOOK_PASSWORD", webhook_password)
        monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TBANK_BUSINESS)

    return _apply


@pytest.fixture
def tochka_config(monkeypatch):
    def _apply(
        token: str = "tochka_test_token",
        customer_code: str = "300000092",
        account: str = "40817810802000000008",
        bic: str = "044525104",
        merchant_id: str = "MF0000000001",
    ) -> None:
        base = "src.infrastructure.payments.tochka_business.CONFIG"
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_API_TOKEN", token)
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_CUSTOMER_CODE", customer_code)
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_ACCOUNT_NUMBER", account)
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_BIC", bic)
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_MERCHANT_ID", merchant_id)
        monkeypatch.setattr(f"{base}.TOCHKA_BUSINESS_BASE_URL", "https://enter.tochka.com/uapi")
        monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)

    return _apply


@pytest.fixture
def patch_wire_provider(monkeypatch):
    _provider_classes = {
        PaymentProviderEnum.TBANK_BUSINESS: TBankBusinessProvider,
        PaymentProviderEnum.TOCHKA_BUSINESS: TochkaBusinessProvider,
    }

    def _patch(provider_enum: PaymentProviderEnum, response_body: dict, status: int = 200) -> dict:
        provider_cls = _provider_classes[provider_enum]
        captured: dict = {"requests": []}

        def handler(request: httpx2.Request) -> httpx2.Response:
            captured["requests"].append(
                {
                    "url": str(request.url),
                    "method": request.method,
                    "headers": dict(request.headers),
                    "body": orjson.loads(request.content) if request.content else None,
                }
            )
            return httpx2.Response(status, json=response_body)

        def stub_or(real):
            def patched_factory(enum):
                if enum == provider_enum:
                    return provider_cls(transport=httpx2.MockTransport(handler))
                return real(enum)

            return patched_factory

        monkeypatch.setattr("src.services.payment_purchase.create_card_provider", stub_or(create_card_provider))
        monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", stub_or(create_wire_provider))
        monkeypatch.setattr("src.services.payment_settlement.create_wire_provider", stub_or(create_wire_provider))
        monkeypatch.setattr("src.services.payment_reconciler.create_payment_provider", stub_or(create_payment_provider))
        monkeypatch.setattr("src.services.payment_reconciler.create_wire_provider", stub_or(create_wire_provider))
        return captured

    return _patch


@pytest.fixture
def mock_json_handler():
    def _make(response_json: dict, status_code: int = 200):
        last: dict = {}

        def handler(request: httpx2.Request) -> httpx2.Response:
            last["request"] = request
            last["url"] = str(request.url)
            last["body"] = orjson.loads(request.content) if request.content else None
            last["headers"] = dict(request.headers)
            return httpx2.Response(status_code, json=response_json)

        handler.last = last
        return handler

    return _make


@pytest.fixture
def basic_auth_header():
    def _make(user: str, password: str) -> dict[str, str]:
        creds = base64.b64encode(f"{user}:{password}".encode()).decode()
        return {"Authorization": f"Basic {creds}"}

    return _make


def _phone_number_defaults(**overrides) -> dict:
    data = {
        "phone_number": f"+7000{uuid4().int % 10_000_000:07d}",
        "friendly_name": f"Test Number {uuid4()}",
        "provider": TelephonyProviderEnum.LIVEKIT,
        "capabilities": {"voice": True, "sms": False},
        "source": PhoneNumberSourceEnum.PROVIDER_RENTED,
        "status": PhoneNumberStatusEnum.ACTIVE,
    }
    data.update(overrides)
    return data


@pytest.fixture
async def create_phone_number(db_session, test_user):
    async def _create(owner=None, **overrides):
        target_user = owner or test_user
        data = {**_phone_number_defaults(), "workspace_id": target_user.workspace_id, **overrides}

        phone = PhoneNumber(**data)
        db_session.add(phone)
        await db_session.commit()
        return phone

    return _create


@pytest.fixture
async def test_phone_number(create_phone_number):
    return await create_phone_number()


class FakeCrypto:
    def encrypt_string(self, plaintext: str) -> tuple[bytes, int]:
        return (plaintext.encode("utf-8"), 1)

    def decrypt_string(self, ciphertext: bytes, version: int) -> str:
        return ciphertext.decode("utf-8")


class FakeRentalManager:
    def __init__(
        self,
        catalog=None,
        regions=None,
        attach=None,
        quote=None,
        available=None,
        ensure_forwarding_error=None,
        ensure_forwarding_side_effect=None,
    ):
        self._catalog = catalog
        self._regions = regions
        self._attach = attach
        self._quote = quote
        self._available = available
        self._ensure_forwarding_error = ensure_forwarding_error
        self._ensure_forwarding_side_effect = ensure_forwarding_side_effect
        self.catalog_calls: list = []
        self.regions_calls: list = []
        self.attach_calls: list = []
        self.quote_calls: list = []
        self.available_calls: list = []
        self.ensure_forwarding_calls: list = []

    async def list_catalog(self, country_code):
        self.catalog_calls.append(country_code)
        return self._catalog or RentalCatalog(country_code=country_code, categories=[])

    async def list_regions(self, country_code, category_name):
        self.regions_calls.append((country_code, category_name))
        if self._regions is not None:
            return self._regions
        if isinstance(self._attach, AttachedRental):
            return [RentalRegion(region_id="1", name="Default", monthly_fee_minor=None, setup_fee_minor=None)]
        return [RentalRegion(region_id="1", name="Default", monthly_fee_minor=None, setup_fee_minor=None)]

    async def quote(self, spec):
        self.quote_calls.append(spec)
        if self._quote is not None:
            if isinstance(self._quote, Exception):
                raise self._quote
            return self._quote
        regions = await self.list_regions(spec.country_code, spec.category_name)
        if not any(r.region_id == spec.region_id for r in regions):
            raise RentalCategoryUnavailableError(f"no region {spec.region_id}")
        attached = self._attach if isinstance(self._attach, AttachedRental) else None
        return RentalQuote(
            monthly_fee_minor=attached.monthly_fee_minor if attached else 37000,
            setup_fee_minor=attached.setup_fee_minor if attached else 0,
        )

    async def list_available(self, spec, limit=20):
        self.available_calls.append((spec, limit))
        if self._available is not None:
            return self._available
        return [
            AvailableNumber(
                number_code="79001112233",
                e164_number="+79001112233",
                monthly_fee_minor=15500,
                setup_fee_minor=60000,
            ),
            AvailableNumber(
                number_code="79004445566",
                e164_number="+79004445566",
                monthly_fee_minor=15500,
                setup_fee_minor=60000,
            ),
        ]

    async def attach(self, spec):
        self.attach_calls.append(spec)
        if isinstance(self._attach, Exception):
            raise self._attach
        return (
            self._attach
            if self._attach is not None
            else AttachedRental(
                provider_resource_id="stub-rental-1",
                e164_number="+74951234567",
                monthly_fee_minor=37000,
            )
        )

    async def ensure_forwarding(self, attached):
        self.ensure_forwarding_calls.append(attached)
        if self._ensure_forwarding_side_effect is not None:
            await self._ensure_forwarding_side_effect()
        if self._ensure_forwarding_error is not None:
            raise self._ensure_forwarding_error


class FakeSipTrunkManager:
    def __init__(self, create_error=None, dispatch_error=None):
        self._create_error = create_error
        self._dispatch_error = dispatch_error
        self.outbound_calls: list[dict] = []
        self.inbound_calls: list[dict] = []
        self.dispatch_calls: list[dict] = []
        self.dispatch_update_calls: list[dict] = []
        self.deleted_ids: list[str] = []
        self.existing_ids: set[str] = set()
        self.mismatched_dispatch_ids: set[str] = set()

    async def create_outbound_trunk(self, name, address, transport, numbers, username, password) -> str:
        self.outbound_calls.append(
            {
                "name": name,
                "address": address,
                "transport": transport,
                "numbers": numbers,
                "username": username,
                "password": password,
            }
        )
        if self._create_error is not None:
            raise self._create_error
        trunk_id = f"OT_{len(self.outbound_calls)}"
        self.existing_ids.add(trunk_id)
        return trunk_id

    async def create_inbound_trunk(self, name, numbers, auth_username, auth_password) -> str:
        self.inbound_calls.append(
            {
                "name": name,
                "numbers": numbers,
                "auth_username": auth_username,
                "auth_password": auth_password,
            }
        )
        if self._create_error is not None:
            raise self._create_error
        trunk_id = f"IT_{len(self.inbound_calls)}"
        self.existing_ids.add(trunk_id)
        return trunk_id

    async def create_dispatch_rule(self, name, inbound_trunk_id) -> str:
        self.dispatch_calls.append({"name": name, "inbound_trunk_id": inbound_trunk_id})
        if self._dispatch_error is not None:
            raise self._dispatch_error
        rule_id = f"DR_{len(self.dispatch_calls)}"
        self.existing_ids.add(rule_id)
        return rule_id

    async def delete_dispatch_rule(self, rule_id) -> bool:
        self.deleted_ids.append(rule_id)
        self.existing_ids.discard(rule_id)
        return True

    async def update_dispatch_rule(self, rule_id, name, inbound_trunk_id) -> bool:
        self.dispatch_update_calls.append({"rule_id": rule_id, "name": name, "inbound_trunk_id": inbound_trunk_id})
        if rule_id not in self.existing_ids:
            return False
        if self._dispatch_error is not None:
            raise self._dispatch_error
        self.mismatched_dispatch_ids.discard(rule_id)
        return True

    async def delete_trunk(self, trunk_id) -> bool:
        self.deleted_ids.append(trunk_id)
        self.existing_ids.discard(trunk_id)
        return True

    async def inbound_trunk_exists(self, trunk_id) -> bool:
        return trunk_id in self.existing_ids

    async def dispatch_rule_exists(self, rule_id) -> bool:
        return rule_id in self.existing_ids

    async def dispatch_rule_matches(self, rule_id, inbound_trunk_id) -> bool:
        return (
            rule_id in self.existing_ids
            and inbound_trunk_id in self.existing_ids
            and rule_id not in self.mismatched_dispatch_ids
        )


@pytest.fixture
def fake_crypto(monkeypatch):
    crypto = FakeCrypto()
    monkeypatch.setattr("src.services.phone_number.get_default_crypto", lambda: crypto)
    return crypto


@pytest.fixture
def patch_rental_manager(monkeypatch):
    def _patch(manager):
        monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: manager)
        return manager

    return _patch


@pytest.fixture
def patched_rental_manager(patch_rental_manager):
    return patch_rental_manager(FakeRentalManager())


@pytest.fixture
def fake_sip_trunks(monkeypatch):
    manager = FakeSipTrunkManager()
    monkeypatch.setattr("src.services.phone_number.LiveKitSipTrunkManager", lambda: manager)
    return manager


class TokenCacheLock(Lock):
    lua_release = None
    lua_extend = None
    lua_reacquire = None


class TokenCacheRedis:
    def __init__(self):
        self.values = {}
        self.lock_options = []

    def _value(self, key):
        entry = self.values.get(key)
        if entry is None:
            return None
        value, deadline = entry
        if deadline is not None and deadline <= asyncio.get_running_loop().time():
            self.values.pop(key, None)
            return None
        return value

    async def get(self, key):
        return self._value(key)

    async def set(self, key, value, ex=None, px=None, nx=False):
        if nx and self._value(key) is not None:
            return False
        ttl = px / 1000 if px is not None else ex
        self.values[key] = (value, asyncio.get_running_loop().time() + ttl if ttl is not None else None)
        return True

    async def delete(self, key):
        self.values.pop(key, None)

    def lock(self, name, **kwargs):
        self.lock_options.append(kwargs)
        return TokenCacheLock(self, name, **kwargs)

    def register_script(self, script):
        async def execute(keys, args, client):
            assert script == Lock.LUA_RELEASE_SCRIPT
            if client._value(keys[0]) != args[0]:
                return 0
            client.values.pop(keys[0], None)
            return 1

        return staticmethod(execute)


@pytest.fixture
def token_cache_backend(monkeypatch):
    redis = TokenCacheRedis()

    @asynccontextmanager
    async def context():
        yield redis

    monkeypatch.setattr(token_cache, "redis_context", context)
    return redis


@pytest.fixture
def integration_crypto_keys(monkeypatch):
    test_key_v1 = Fernet.generate_key().decode()
    test_key_v2 = Fernet.generate_key().decode()
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V1", test_key_v1)
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V2", test_key_v2)
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_CURRENT_VERSION", 1)
    get_default_crypto.cache_clear()
    yield
    get_default_crypto.cache_clear()


@pytest.fixture
def clean_integration_registry():
    providers_snapshot = dict(integration_registry.PROVIDERS)
    prefixes_snapshot = dict(integration_registry.TOOL_PREFIXES)
    integration_registry.PROVIDERS.clear()
    integration_registry.TOOL_PREFIXES.clear()
    yield
    integration_registry.PROVIDERS.clear()
    integration_registry.TOOL_PREFIXES.clear()
    integration_registry.PROVIDERS.update(providers_snapshot)
    integration_registry.TOOL_PREFIXES.update(prefixes_snapshot)


def _integration_fake_tool() -> ToolDefinition:
    return ToolDefinition(
        name="yclients_book_appointment",
        description="Book an appointment in YCLIENTS.",
        writes_external=True,
        parameters={
            "type": "object",
            "properties": {"service_id": {"type": "integer"}},
            "required": ["service_id"],
        },
    )


@pytest.fixture
def fake_integration_spec_factory():
    def _make(
        provider: IntegrationProviderEnum = IntegrationProviderEnum.YCLIENTS,
        tool_prefix: str = "yclients_",
        validator_result: ConnectResult | Exception | None = None,
        executor_result: str | IntegrationOutcome | Exception | None = None,
        auth_type: IntegrationAuthTypeEnum = IntegrationAuthTypeEnum.STATIC_TOKEN,
        marketplace_listing_url: str | None = None,
        marketplace_install_result=None,
        ready: bool = True,
    ) -> ProviderSpec:
        if validator_result is None:
            validator_result = ConnectResult(
                external_account_id=f"acct-{uuid4()}",
                external_account_name="Fake Account",
                config={"timezone": "Europe/Moscow"},
            )
        if executor_result is None:
            executor_result = "ok"

        async def _validator(_creds: dict[str, Any]) -> ConnectResult:
            if isinstance(validator_result, Exception):
                raise validator_result
            return validator_result

        async def _executor(_ctx: IntegrationContext, _name: str, _args: dict[str, Any]) -> IntegrationOutcome:
            if isinstance(executor_result, Exception):
                raise executor_result
            if isinstance(executor_result, IntegrationOutcome):
                return executor_result
            return IntegrationOutcome.written(executor_result)

        installer = None
        if marketplace_install_result is not None:

            async def _installer(_query: dict[str, Any]):
                if isinstance(marketplace_install_result, Exception):
                    raise marketplace_install_result
                return marketplace_install_result

            installer = _installer

        fields: tuple[AuthField, ...] = (
            ()
            if auth_type == IntegrationAuthTypeEnum.MARKETPLACE_INSTALL
            else (AuthField(key="user_token", label_i18n_key="user_token", kind=IntegrationAuthFieldKindEnum.SECRET),)
        )

        return ProviderSpec(
            provider=provider,
            name_i18n_key="integrations_yclients_name",
            description_i18n_key="integrations_yclients_description",
            auth_method=AuthMethod(type=auth_type, fields=fields),
            tool_prefix=tool_prefix,
            tools=(_integration_fake_tool(),),
            validator=_validator,
            executor=_executor,
            ready=ready,
            marketplace_listing_url=marketplace_listing_url,
            marketplace_installer=installer,
        )

    return _make


@pytest.fixture
def yclients_spec_factory(fake_integration_spec_factory):
    def factory(**kwargs):
        return replace(fake_integration_spec_factory(**kwargs), tools=yclients_provider.SPEC.tools)

    return factory


@pytest.fixture
def patch_integration_client(monkeypatch):
    def _patch(client_class: type, handler) -> None:
        transport = httpx2.MockTransport(handler)
        real_init = client_class.__init__

        def _wrapped(self, *args, **kwargs):
            kwargs["transport"] = transport
            real_init(self, *args, **kwargs)

        monkeypatch.setattr(client_class, "__init__", _wrapped)

    return _patch


@pytest.fixture
async def create_knowledge_document(db_session, test_user):
    async def _create(owner=None, **overrides):
        user = owner or test_user
        doc_data = {
            "filename": f"test-{uuid4()}.txt",
            "original_filename": f"test-{uuid4()}.txt",
            "content_type": "text/plain",
            "file_size": 100,
            "storage_key": f"knowledge/{user.workspace_id}/test.txt",
            "status": KnowledgeDocumentStatusEnum.READY,
            "workspace_id": user.workspace_id,
        }
        doc_data.update(overrides)
        doc = KnowledgeDocument(**doc_data)
        db_session.add(doc)
        await db_session.commit()
        return doc

    return _create


@pytest.fixture
async def committed_knowledge_document(_override_db, monkeypatch):
    monkeypatch.setattr("src.infrastructure.db.async_session_maker", async_session_maker)
    async with async_session_maker() as db:
        workspace = Workspace(name="Concurrent ingestion", slug=f"ingest-{uuid4().hex}")
        db.add(workspace)
        await db.flush()
        doc = KnowledgeDocument(
            workspace_id=workspace.id,
            filename="race.txt",
            original_filename="race.txt",
            content_type="text/plain",
            file_size=4,
            storage_key="synthetic/race.txt",
        )
        db.add(doc)
        await db.commit()
        doc_id, workspace_id = doc.id, workspace.id
    try:
        yield doc_id, workspace_id
    finally:
        async with async_session_maker() as db:
            await db.execute(
                delete(PendingExternalDeletion).where(PendingExternalDeletion.workspace_id == workspace_id)
            )
            await db.execute(delete(Workspace).where(Workspace.id == workspace_id))
            await db.commit()


@dataclass
class KnowledgeRace:
    assistant: Assistant
    documents: list[KnowledgeDocument]
    store_id: str
    current_session: ContextVar = field(default_factory=lambda: ContextVar("knowledge_race_session"))
    pids: set[int] = field(default_factory=set)

    @asynccontextmanager
    async def session(self):
        async with db_context() as db:
            token = self.current_session.set(db)
            self.pids.add(await db.scalar(select(func.pg_backend_pid())))
            await db.commit()
            try:
                yield db
            finally:
                self.current_session.reset(token)

    def assert_released(self):
        assert not self.current_session.get().in_transaction()

    async def save(self, documents):
        async with self.session() as db:
            return await AssistantService(db).update_assistant(
                self.assistant.id,
                AssistantUpdate(knowledge_document_ids=[doc.id for doc in documents]),
                self.assistant.workspace_id,
            )

    async def selected(self):
        async with db_context() as db:
            return set(
                await db.scalars(
                    select(assistant_knowledge_documents.c.knowledge_document_id).where(
                        assistant_knowledge_documents.c.assistant_id == self.assistant.id
                    )
                )
            )


@pytest.fixture
async def knowledge_race(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_update_provider_mocks,
    monkeypatch,
):
    assistant = committed_billing_assistant
    docs = committed_assistant_documents
    backend = get_knowledge_backend()
    store_id = await backend.create_store(label=f"assistant_{assistant.id}")
    async with db_context() as db:
        await db.execute(update(Assistant).where(Assistant.id == assistant.id).values(vector_store_id=store_id))
        for doc in docs:
            file_id = await backend.upload_file(doc.filename, b"private fact", doc.content_type)
            doc.vector_store_file_id = file_id
            await db.execute(
                update(KnowledgeDocument).where(KnowledgeDocument.id == doc.id).values(vector_store_file_id=file_id)
            )
        await db.execute(
            assistant_knowledge_documents.insert(),
            [{"assistant_id": assistant.id, "knowledge_document_id": doc.id} for doc in docs],
        )
        await db.commit()
    await backend.attach(store_id, docs[1].vector_store_file_id)
    race = KnowledgeRace(assistant, docs, store_id)
    monkeypatch.setattr("src.services.knowledge.get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(knowledge_tasks, "db_context", race.session)
    yield race, backend


@pytest.fixture
async def kb_answer_server(monkeypatch):
    clients = []

    def start(deltas: list[str], terminal: str | None, keep_open: bool):
        requests = []
        closed = []

        class ResponseStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                events = [{"type": "response.output_text.delta", "delta": delta} for delta in deltas]
                if terminal is not None:
                    events.append({"type": terminal, "response": {"usage": {"input_tokens": 41, "output_tokens": 7}}})
                yield b"".join(b"data: " + orjson.dumps(event) + b"\n\n" for event in events)
                if keep_open:
                    await asyncio.Future()

            async def aclose(self):
                closed.append(True)

        def handle(request):
            if request.url.path.endswith("/search"):
                return httpx2.Response(200, json={"data": []})
            requests.append(orjson.loads(request.content))
            return httpx2.Response(200, stream=ResponseStream(), headers={"Content-Type": "text/event-stream"})

        client = AsyncOpenAI(
            api_key="test-key",
            base_url="https://stub.invalid/v1",
            http_client=AsyncClient(transport=httpx2.MockTransport(handle)),
        )
        clients.append(client)
        monkeypatch.setattr("src.services.knowledge_backends.get_yandex_vector_store_client", lambda: client)
        return requests, closed

    yield start
    for client in clients:
        await client.close()


@pytest.fixture
def mock_vs_client(monkeypatch):
    client = MagicMock()
    client.vector_stores = MagicMock()
    client.vector_stores.create = AsyncMock()
    client.vector_stores.delete = AsyncMock()
    client.vector_stores.search = AsyncMock()
    client.vector_stores.files = MagicMock()
    client.vector_stores.files.create_and_poll = AsyncMock()
    client.vector_stores.files.delete = AsyncMock()
    client.vector_stores.files.list = AsyncMock()
    client.files = MagicMock()
    client.files.create = AsyncMock()
    client.files.delete = AsyncMock()
    monkeypatch.setattr("src.services.knowledge_backends.get_yandex_vector_store_client", lambda: client)
    return client


@pytest.fixture
def sent_emails():
    with patch("src.api.auth.send_verification_email_task.kiq", new_callable=AsyncMock) as kiq:
        yield kiq


@pytest.fixture
def mock_send_email():
    mock_send = AsyncMock(return_value=True)
    tripwire = AsyncMock(
        side_effect=AssertionError(
            "Unpatched send_email consumer detected. Add the importing module "
            "to tests/conftest.py::SEND_EMAIL_CONSUMERS so mock_send_email "
            "covers it."
        )
    )
    with ExitStack() as stack:
        for target in SEND_EMAIL_CONSUMERS:
            stack.enter_context(patch(target, new=mock_send))
        stack.enter_context(patch("src.infrastructure.email.send_email", new=tripwire))
        yield mock_send


@pytest.fixture
async def postbox_server(monkeypatch):
    state = {
        "requests": [],
        "responses": [(200, {"MessageId": "postbox-test-message"})],
        "received": asyncio.Event(),
        "release": None,
    }

    async def receive(request):
        state["requests"].append({"body": await request.json(), "headers": dict(request.headers)})
        state["received"].set()
        if state["release"] is not None:
            await state["release"].wait()
        status, body = state["responses"][min(len(state["requests"]) - 1, len(state["responses"]) - 1)]
        if status == 0:
            request.transport.close()
            return web.Response()
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_post("/v2/email/outbound-emails", receive)
    async with TestServer(app) as server:
        monkeypatch.setattr(CONFIG, "EMAIL_ENABLED", True)
        monkeypatch.setattr(CONFIG, "POSTBOX_ACCESS_KEY", "postbox-test-access")
        monkeypatch.setattr(CONFIG, "POSTBOX_SECRET_KEY", "postbox-test-secret")
        monkeypatch.setattr(CONFIG, "POSTBOX_ENDPOINT", str(server.make_url("/")).rstrip("/"))
        monkeypatch.setattr(CONFIG, "POSTBOX_REGION", "ru-central1")
        monkeypatch.setattr(CONFIG, "EMAIL_DOMAIN", "alloya.ru")
        yield state


@pytest.fixture
def clean_notification_registry():
    snapshot = dict(NOTIFICATION_CHANNELS)
    NOTIFICATION_CHANNELS.clear()
    yield
    NOTIFICATION_CHANNELS.clear()
    NOTIFICATION_CHANNELS.update(snapshot)


@pytest.fixture
def configured_telegram(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_BOT_USERNAME", "alloya_test_bot")
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_BOT_TOKEN", "telegram-token")
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_WEBHOOK_SECRET", "telegram-webhook-secret")


@pytest.fixture
def configured_max(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.MAX_BOT_USERNAME", "alloya_test_bot")
    monkeypatch.setattr("src.config.CONFIG.MAX_BOT_TOKEN", "max-token")
    monkeypatch.setattr("src.config.CONFIG.MAX_WEBHOOK_SECRET", "max-webhook-secret")


@pytest.fixture
def resolvable_webhook_urls(monkeypatch):
    monkeypatch.setattr("src.services.webhook.assert_safe_url", lambda url: ("203.0.113.10",))


@pytest.fixture
async def receiver():
    r = Receiver()
    yield r
    await r.stop()


@pytest.fixture
def plain_transport():
    return httpx2.AsyncHTTPTransport()


def _redis_client_as(username: str, password: str) -> Redis:
    parts = urlsplit(CONFIG.REDIS_URL)
    netloc = f"{username}:{password}@{parts.hostname}:{parts.port or 6379}"
    url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return Redis.from_url(url, decode_responses=True)


@pytest.fixture
async def create_acl_client():
    created = []

    async def _create(*channel_rules: str) -> Redis:
        username = f"probe-{uuid4().hex[:8]}"
        password = uuid4().hex
        async with redis_context() as redis:
            await redis.execute_command("ACL", "SETUSER", username, "on", f">{password}", "~*", *channel_rules, "+@all")
        client = _redis_client_as(username, password)
        created.append((username, client))
        return client

    yield _create

    for username, client in created:
        await client.aclose()
        async with redis_context() as redis:
            await redis.execute_command("ACL", "DELUSER", username)


@pytest.fixture
async def clean_global_rate_limit(redis_client):
    key = RateLimitConfig.get_global_livekit_rate_limit_key()
    await redis_client.delete(f"{key}:tokens", f"{key}:last_update")
    yield
    await redis_client.delete(f"{key}:tokens", f"{key}:last_update")


@pytest.fixture
async def clean_rate_limit_key(redis_client):
    keys_to_clean = []

    def track_key(key: str) -> str:
        keys_to_clean.append(key)
        return key

    yield track_key

    for key in keys_to_clean:
        await redis_client.delete(key)
        await redis_client.delete(f"{key}:tokens")
        await redis_client.delete(f"{key}:last_update")


@pytest.fixture
def broker_down(monkeypatch):
    async def _refuse(self, *args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(AsyncTaskiqDecoratedTask, "kiq", _refuse)


@pytest.fixture
async def start_synthesizer(monkeypatch):
    servers = []

    async def start(servicer):
        server = grpc.aio.server()
        tts_service_pb2_grpc.add_SynthesizerServicer_to_server(servicer, server)
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        servers.append(server)
        monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", f"127.0.0.1:{port}")
        monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
        monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "test-key")
        get_ai_studio.cache_clear()
        return servicer

    yield start
    for server in servers:
        await server.stop(None)
    get_ai_studio.cache_clear()


@pytest.fixture
async def synthesizer(start_synthesizer):
    return await start_synthesizer(FakeSynthesizer())


@pytest.fixture
async def start_recognizer(monkeypatch):
    servers = []

    async def start(servicer):
        server = grpc.aio.server()
        stt_service_pb2_grpc.add_RecognizerServicer_to_server(servicer, server)
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        servers.append(server)
        monkeypatch.setattr(CONFIG, "SPEECHKIT_STT_ENDPOINT", f"127.0.0.1:{port}")
        monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
        monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "test-key")
        get_ai_studio.cache_clear()
        return servicer

    yield start
    for server in servers:
        await server.stop(None)


@pytest.fixture
def clear_eou_detector_cache():
    end_of_utterance_detector.cache_clear()
    yield
    end_of_utterance_detector.cache_clear()


@pytest.fixture
def native_vendor_seams(monkeypatch):
    requests, streams, synthesized = [], [], []
    reply = {
        "speech": "Цена 1500 рублей.",
        "tool": None,
        "usage": True,
        "intent": "question",
        "actions": [],
        "callback": None,
    }

    class Recognizer:
        def __init__(self):
            self.audio = bytearray()
            self.finished = asyncio.Event()
            streams.append(self)

        async def send(self, pcm):
            self.audio.extend(pcm)

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("Сколько стоит?", True)

    async def create(**kwargs):
        requests.append(kwargs)
        tool = reply["tool"] or {
            "id": f"call_conversation_turn_{len(requests)}",
            "type": "function",
            "function": {
                "name": "conversation_turn",
                "arguments": orjson.dumps(
                    {
                        "basis": "Условия компании учтены",
                        "action": "stay",
                        "actions": reply["actions"],
                        "intent": reply["intent"],
                        "speech": reply["speech"],
                        "callback": reply["callback"],
                    }
                ).decode(),
            },
        }
        completion = ChatCompletion.model_validate(
            {
                "id": f"chatcmpl_native_{len(requests)}",
                "object": "chat.completion",
                "created": 0,
                "model": VOICE_ANSWER_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [tool],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 1185,
                    "completion_tokens": 7,
                    "total_tokens": 1192,
                    "prompt_tokens_details": {"cached_tokens": 1168},
                }
                if reply["usage"]
                else None,
            }
        )
        return completion_response(completion, kwargs)

    async def synthesize(fragments, voice, role, rate, timeout, usage):
        async for fragment in fragments:
            synthesized.append(fragment)
            usage.submitted_characters += len(fragment)
            pcm = b"\x01\x00" * 480
            usage.received_bytes += len(pcm)
            yield pcm
        usage.completed = True

    async def synthesize_line(text, voice, role, sample_rate, timeout, usage):
        speech = SynthesizedSpeech(b"\x01\x00" * 480, (SpeechWord(text, 0, 20),))
        usage.attempts.append(StreamingSynthesisUsage(len(text), len(speech.data), True))
        return speech

    def prime_prepared_lines(handler):
        for line in handler._cp_spoken_lines_to_warm(handler.assistant_config):
            SPOKEN_LINES.put(
                handler._cp_spoken_line_key(line, handler.assistant_config),
                SynthesizedSpeech(b"\x01\x00" * 480, (SpeechWord(line, 0, 20),)),
            )

    monkeypatch.setattr(
        cascade_module, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: Recognizer())
    )
    monkeypatch.setattr(
        cascade_module,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        ),
    )
    monkeypatch.setattr(cascade_module, "stream_speech", synthesize)
    monkeypatch.setattr(control_plane_module, "synthesize_timed_line", synthesize_line)
    return SimpleNamespace(
        requests=requests,
        streams=streams,
        synthesized=synthesized,
        reply=reply,
        prime_prepared_lines=prime_prepared_lines,
    )


@pytest.fixture
def native_stage_database(db_session, monkeypatch):
    session_maker = db_mod.async_session_maker
    lock = asyncio.Lock()

    @asynccontextmanager
    async def serialized_session():
        async with lock, session_maker() as db:
            yield db

    monkeypatch.setattr(db_mod, "async_session_maker", serialized_session)
    return db_session


@pytest.fixture
def mock_call_handler():
    handler = MagicMock()
    handler.call_id = "test-call-123"
    handler.update_call_messages = AsyncMock()
    return handler


@pytest.fixture
def event_dispatcher():
    return EventDispatcher(name="TestDispatcher")


@pytest.fixture
def dtmf_handler(mock_call_handler):
    return CallDTMFHandler(mock_call_handler)


@pytest.fixture
def tool_context(assistant_config_factory):
    return ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id=str(uuid4()),
    )


@pytest.fixture
def tool_dispatcher(tool_context):
    return ToolDispatcher(ctx=tool_context)


@pytest.fixture
def call_tools_executor(assistant_config_factory):
    def factory(workspace_id=None, call_sid="CA_test", forward_phone=None, **call_overrides):
        handler = make_call_handler(
            assistant_config=assistant_config_factory(forward_phone_number=forward_phone),
            update_call_messages=AsyncMock(),
            request_hangup=AsyncMock(),
            enter_monitor_mode=AsyncMock(),
            _cp_play_reengagement=AsyncMock(),
        )
        handler.call.workspace_id = workspace_id or uuid4()
        handler.call.call_sid = call_sid
        handler.call.direction = CallDirectionEnum.OUTGOING
        handler.call.called_number = call_overrides.get("called_number", "+791111111111")
        handler.call.outgoing_number = call_overrides.get("outgoing_number", "+792222222222")
        handler.telephony_control.transfer_call.return_value = True
        executor = handler.tools_executor
        dispatcher = executor._ensure_dispatcher()
        dispatcher.execute_integration_tool = AsyncMock(return_value=None)
        dispatcher.execute_mcp_tool = AsyncMock(return_value=None)
        return executor, handler

    return factory


@pytest.fixture
def caller_finished(monkeypatch):
    verdict = AsyncMock(
        return_value=SimpleNamespace(
            output=CallEnding(question_pending=False, caller_closes=True),
            usage=RunUsage(),
        )
    )
    monkeypatch.setattr(call_end_agent, "run", verdict)
    return verdict


@pytest.fixture
async def control_handler():
    handler = make_call_handler()
    handler.call_id = "test-control"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.transfer_count = 0
    handler._control_task = None
    handler._routed_this_utterance = False
    handler.assistant_config = make_assistant_config(
        teammates=[],
        team_id=uuid4(),
        workspace_id=uuid4(),
        forward_phone_number="+79991112233",
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
        name="Координатор",
        specialty=None,
        description="Принимаю входящие звонки",
        voice="sofia",
    )
    handler.call = SimpleNamespace(
        workspace_id=uuid4(),
        id=uuid4(),
        call_variables=None,
        direction=CallDirectionEnum.INCOMING,
    )
    handler.swap_active_assistant = AsyncMock()
    handler.request_hangup = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.lifecycle_manager = SimpleNamespace(drain_playback=AsyncMock())
    handler.tools_executor.execute_transfer = AsyncMock()
    handler.tools_executor._send_tool_response = AsyncMock()
    handler.tools_executor.handle_tool_call = AsyncMock()
    handler.tools_executor.prewarm = AsyncMock()
    yield handler
    await drain_handlers([handler])


@pytest.fixture
async def committed_handler(committed_billing_database, monkeypatch):
    async with db_context() as db:
        workspace = Workspace(name="Transcript ordering", slug=f"transcript-{uuid4().hex}")
        db.add(workspace)
        await db.flush()
        call = Call(
            workspace_id=workspace.id,
            called_number="+79991234567",
            outgoing_number="+79997654321",
            currency=CurrencyEnum.RUB,
        )
        db.add(call)
        await db.commit()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    return make_call_handler(call=call)


@pytest.fixture
async def quiet_handler():
    handlers = []

    def configure(handler):
        handler.update_call_messages = AsyncMock(return_value=True)
        if isinstance(handler, CallWebSocketHandler):
            handler._persist_reserved_call_message = AsyncMock(
                side_effect=lambda row, message, replaces: (row, None, replaces)
            )
            handler._publish_live_transcript = AsyncMock()
        handler._launch_control_decision = Mock()
        handler._cp_commit_assistant_turn = AsyncMock()
        handler._cp_persist_audio_history = AsyncMock()
        handler._cp_send_response_audio = AsyncMock(wraps=handler._cp_send_response_audio)
        handler._cp_record_response_usage = AsyncMock()
        handler._cp_spawn_control_tail = Mock()
        handlers.append(handler)
        return handler

    yield configure
    tasks = [handler._patience_task for handler in handlers if handler._patience_task is not None]
    for task in tasks:
        if not task.done():
            task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for handler in handlers:
        await handler._cp_drain_history()
    errors = [result for result in results if isinstance(result, Exception)]
    if errors:
        raise ExceptionGroup("Patience release tasks failed", errors)


@pytest.fixture
def brief_whisper_deadline(monkeypatch):
    monkeypatch.setattr(LiveConnectionManager, "WHISPER_DELIVERY_TIMEOUT", 0.2)


@pytest.fixture
def every_fake_participant_is_the_caller(monkeypatch):
    monkeypatch.setattr("src.handlers.call_helpers.telephony.livekit_bridge._is_sip_participant", lambda p: True)


@pytest.fixture
def platform_speech_costs(monkeypatch):
    recorded = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", recorded)
    monkeypatch.setattr(control_plane_module.CostService, "record_estimate", AsyncMock())
    return recorded


@pytest.fixture
def silent_line_synthesis(monkeypatch):
    async def synthesize(text, voice, role, sample_rate, timeout, usage):
        speech = SynthesizedSpeech(b"\x00\x00" * 240, (SpeechWord(text, 0, 30),))
        usage.attempts.append(StreamingSynthesisUsage(len(text), len(speech.data), True))
        return speech

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_timed_line", synthesize)


@pytest.fixture
def no_idle_echo_tail(monkeypatch):
    fast = replace(TIMEOUTS, IDLE_ECHO_TAIL=0.0)
    monkeypatch.setattr("src.handlers.call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.web_call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.TIMEOUTS", fast)


@pytest.fixture
async def lifecycle_leg(create_call, db_session, monkeypatch):
    handlers = []
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    session_maker = db_mod.async_session_maker
    session_lock = asyncio.Lock()

    @asynccontextmanager
    async def serialized_session():
        async with session_lock, session_maker() as db:
            yield db

    monkeypatch.setattr(db_mod, "async_session_maker", serialized_session)

    async def make(make_leg):
        clock = DrivenClock()
        clock.advance(2)
        leg = make_leg(clock=clock)
        h = leg.h
        handlers.append(h)
        h.realtime = CascadeProvider()
        h.assistant_config = h.assistant_config.model_copy(update={"teammates": []})
        h._launch_control_decision = Mock()
        h._cp_spawn_control_tail = Mock()
        h._cp_spawn_tool_call = AsyncMock()
        if leg.name == "telephony":
            h.call = await create_call()
            db_session.expunge(h.call)
            h.update_call_messages = CallWebSocketHandler.update_call_messages.__get__(h)
            h._persist_reserved_call_message = CallWebSocketHandler._persist_reserved_call_message.__get__(h)
            h._publish_live_transcript = CallWebSocketHandler._publish_live_transcript.__get__(h)
            h.recorder = CallRecorder()
            h.recorder.get_offset_ms = Mock(side_effect=lambda: int(h.clock.now() * 1000))
            h._mirror_pcm = AsyncMock()
            monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
        else:
            h.send_to_browser = AsyncMock(wraps=type(h).send_to_browser.__get__(h))
        return leg

    try:
        yield make
    finally:
        await drain_handlers(handlers)


@pytest.fixture
def withdrawn_callback(monkeypatch):
    async def withdrawn(prompt, **kwargs):
        turns = orjson.loads(prompt)
        result = ExtractedCallback(
            request_turn=next(row["turn"] for row in reversed(turns) if row["speaker"] == SpeakerEnum.CALLER),
            request_state=CallbackRequestEnum.WITHDRAWN,
            destination=CallbackDestinationEnum.UNCHANGED,
        )
        return SimpleNamespace(output=result, usage=None)

    extract = AsyncMock(side_effect=withdrawn)
    monkeypatch.setattr(callback_extract_agent, "run", extract)
    return extract


@pytest.fixture
async def parity_boundaries(monkeypatch):
    monkeypatch.setattr(control_plane_module, "can_workspace_make_calls", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(control_plane_module.CostService, "record_estimate", AsyncMock())
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
    owners = set()

    def tracked(factory):
        def make(**overrides):
            handler = factory(**overrides)
            owners.add(handler)
            return handler

        return make

    monkeypatch.setattr(_parity, "make_call_handler", tracked(_parity.make_call_handler))
    monkeypatch.setattr(_parity, "make_web_handler", tracked(_parity.make_web_handler))
    yield
    await drain_handlers(list(owners))


@pytest.fixture
def team_swap_leaves(monkeypatch):
    async def load(assistant_id, workspace_id):
        return _parity.TEAM_CONFIG_BY_ID.get(assistant_id)

    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(side_effect=load)),
    )
    monkeypatch.setattr("src.handlers.call.persist_call_record", AsyncMock())


@pytest.fixture
async def replay_boundaries(monkeypatch):
    handlers = []

    def tracked(factory):
        def make(**overrides):
            handler = factory(**overrides)
            handlers.append(handler)
            return handler

        return make

    monkeypatch.setattr(_replay, "make_call_handler", tracked(_replay.make_call_handler))
    monkeypatch.setattr(_replay, "make_web_handler", tracked(_replay.make_web_handler))
    monkeypatch.setattr(
        control_plane_module,
        "decide_route",
        AsyncMock(return_value=ControlOutcome(action=ControlAction.STAY, target=None, usage=None)),
    )
    result = Mock()
    result.scalar_one.side_effect = utcnow
    db = SimpleNamespace(add=Mock(), execute=AsyncMock(return_value=result), flush=AsyncMock(), commit=AsyncMock())
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=db)
    context.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr("src.handlers.call.db_context", Mock(return_value=context))
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_cost", AsyncMock())
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_estimate", AsyncMock())
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_chat_completion", AsyncMock())
    yield
    await drain_handlers(handlers)


@pytest.fixture
async def mcp_probe_tools():
    registered = {tool.name for tool in await telephony_mcp.list_tools()}
    yield
    for tool in await telephony_mcp.list_tools():
        if tool.name not in registered:
            telephony_mcp.remove_tool(tool.name)
