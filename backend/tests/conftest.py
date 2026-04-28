import asyncio
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch
from uuid import uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import src.infrastructure.firecrawl as firecrawl_module
import src.infrastructure.openrouter as openrouter_module
import src.security.password as pw_module
from src.ai.tool_definitions import ToolDefinition
from src.enums.assistant import FirstMessageModeEnum, OpenAIVoiceEnum
from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import CurrencyEnum, LanguageEnum
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum, WebsiteSourceStatusEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    TelephonyProviderEnum,
)
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import EventDispatcher, OpenAIEventDispatcher
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.chat_playground import ChatPlaygroundHandler
from src.infrastructure.db import engine, get_db
from src.infrastructure.rate_limiter import RateLimitConfig
from src.infrastructure.redis import get_redis, redis_context
from src.infrastructure.storage import init_storage, save_file
from src.integrations import registry as integration_registry
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationContext,
    ProviderSpec,
)
from src.integrations.crypto import get_default_crypto
from src.main import app
from src.models.billing import BillingPlan, Payment, PaymentMethod, Subscription
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.knowledge_document import KnowledgeDocument
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from src.models.website_page import WebsitePage
from src.models.website_source import WebsiteSource
from src.notifications.registry import CHANNELS as NOTIFICATION_CHANNELS
from src.schemas.assistant import AssistantCreate
from src.schemas.call import AssistantConfig
from src.security.jwt import create_access_token
from src.services.assistant import AssistantService
from src.services.live import LiveConnectionManager
from src.services.numbers import AttachedRental, AttachedSipTrunk, RentalCatalog, RentalRegion, SipTestResult
from src.services.plan_catalog import reconcile_plan_catalog
from src.services.user import UserService
from src.services.website_crawler import WebsiteCrawlerService
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow


@pytest.fixture(scope="session", autouse=True)
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def db_session():
    async with engine.connect() as connection:
        await connection.begin()
        async with AsyncSession(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            expire_on_commit=False,
        ) as session:
            yield session
        await connection.rollback()


@pytest.fixture(autouse=True)
async def override_db(db_session, monkeypatch):

    @asynccontextmanager
    async def _test_session():
        yield db_session

    monkeypatch.setattr("src.infrastructure.db.async_session_maker", _test_session)

    async def _dep_override():
        yield db_session

    app.dependency_overrides[get_db] = _dep_override
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture(scope="session", autouse=True)
async def setup_storage():
    await init_storage()


@pytest.fixture(scope="session", autouse=True)
async def setup_plan_catalog():
    await reconcile_plan_catalog()


@pytest.fixture(scope="session", autouse=True)
def fast_password_hashing():
    # Use minimal Argon2 params to speed up tests (~1ms vs ~200ms per hash).
    pw_module.ph = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture
async def redis_client():
    async for redis in get_redis():
        yield redis


@pytest.fixture
async def test_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as ac:
        yield ac


@pytest.fixture
def mock_httpx_client():
    def _build(handler) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=15.0)

    return _build


@pytest.fixture
async def patch_httpx_for_testing(monkeypatch, test_client):

    await test_client.delete("/testing/tools/requests")  # clear any previous test state

    original_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = ASGITransport(app=app)
        kwargs["base_url"] = "http://test"
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)


@pytest.fixture
async def create_test_user(db_session):
    async def create(**kwargs):
        user_service = UserService(db_session)
        user_data = {"email": f"test-{uuid4()}@example.com", "password": "testpassword123"}
        user_data.update(kwargs)

        # Extract password (service will hash it).
        password = user_data.pop("password")

        # Create user (also creates workspace).
        user = await user_service.create_user(email=user_data.get("email"), password=password)

        # Update additional fields if provided.
        if kwargs:
            update_fields = {}
            if "is_active" in kwargs:
                update_fields["is_active"] = kwargs["is_active"]
            if "workspace_role" in kwargs:
                update_fields["workspace_role"] = kwargs["workspace_role"]

            if update_fields:
                await user_service.update_user_fields(user, **update_fields)

        # Store original password for test convenience.
        user._test_password = password
        return user

    return create


@pytest.fixture
async def test_user(create_test_user):
    return await create_test_user()


@pytest.fixture
async def auth_headers(test_user):
    access_token = create_access_token(test_user.id)
    return {"Authorization": f"Bearer {access_token}"}


@pytest.fixture
async def create_auth_headers(create_test_user):
    async def _create(**kwargs):
        user = await create_test_user(**kwargs)
        token = create_access_token(user.id)
        return {"Authorization": f"Bearer {token}"}

    return _create


@pytest.fixture
async def refresh_cookie(test_client, test_user):
    response = await test_client.post("/auth/login", json={"email": test_user.email, "password": "testpassword123"})
    assert response.status_code == 200
    cookie = response.cookies.get("refresh_token")
    assert cookie is not None
    return cookie


def _assistant_defaults(**overrides) -> dict:
    data = {
        "name": f"Assistant {uuid4()}",
        "system_prompt": "You are a helpful AI assistant with full context.",
        "language": LanguageEnum.EN.value,
        "voice": OpenAIVoiceEnum.ALLOY.value,
        "llm_model": "gpt-realtime-1.5",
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
            "language": LanguageEnum.EN,
            "voice": OpenAIVoiceEnum.ALLOY,
            "llm_model": "gpt-realtime-1.5",
            "enabled_builtin_tools": [],
            "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST,
            "max_duration_seconds": 300,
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
async def create_call(db_session, test_user):
    async def _create(owner=None, with_recording=False, **overrides):
        target_user = owner or test_user
        data = {
            "direction": CallDirectionEnum.OUTGOING,
            "called_number": "+1234567890",
            "outgoing_number": "+0987654321",
            "status": CallStatusEnum.COMPLETED,
            "workspace_id": target_user.workspace_id,
            "currency": CurrencyEnum.RUB,
            "duration": 60,
            "assistant_config": {
                "workspace_id": str(target_user.workspace_id),
                "name": "Test Assistant",
                "voice": OpenAIVoiceEnum.ALLOY.value,
                "llm_model": "gpt-realtime-1.5",
                "system_prompt": "You are a helpful assistant.",
                "language": LanguageEnum.EN.value,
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
async def test_call(create_call):
    return await create_call(with_recording=True)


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
    # Block forever on receive() by default — simulates a live WebSocket waiting
    # for data.  Tests that need disconnect detection can override with
    # ws.receive = AsyncMock(side_effect=WebSocketDisconnect()).
    ws.receive = AsyncMock(side_effect=_block_forever)
    return ws


@pytest.fixture
def event_dispatcher():
    return EventDispatcher(name="TestDispatcher")


@pytest.fixture
def openai_dispatcher():
    return OpenAIEventDispatcher()


@pytest.fixture
def playground_handler(mock_websocket, assistant_config_factory):
    return ChatPlaygroundHandler(
        websocket=mock_websocket,
        assistant_config=assistant_config_factory(),
        user_id=uuid4(),
        assistant_id=uuid4(),
    )


@pytest.fixture
def dtmf_handler(mock_call_handler):
    return CallDTMFHandler(mock_call_handler)


@pytest.fixture
def mock_call_handler():
    handler = MagicMock()
    handler.call_id = "test-call-123"
    handler.update_call_messages = AsyncMock()
    return handler


@pytest.fixture
def mock_provider_ws():
    ws = AsyncMock()
    state_mock = MagicMock()
    state_mock.name = "OPEN"
    type(ws).state = PropertyMock(return_value=state_mock)
    return ws


def _phone_number_defaults(**overrides) -> dict:
    data = {
        "phone_number": f"+1415555{str(uuid4().int)[:4]}",
        "friendly_name": f"Test Number {uuid4()}",
        "provider": TelephonyProviderEnum.TWILIO,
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
            "chunk_count": 1,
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
async def test_knowledge_document(create_knowledge_document):
    return await create_knowledge_document()


@pytest.fixture
async def create_campaign(db_session, test_user, create_assistant):
    async def _create(owner=None, **overrides):
        target_user = owner or test_user
        assistant = overrides.pop("assistant", None) or await create_assistant(owner=target_user)

        data = {
            "name": f"Test Campaign {uuid4()}",
            "description": "Test campaign description",
            "assistant_id": assistant.id,
            "workspace_id": target_user.workspace_id,
            "created_by_id": target_user.id,
            "schedule_type": ScheduleTypeEnum.IMMEDIATE,
            "call_list": [{"phone": "+1234567890", "name": "Test Contact"}],
            "status": CampaignStatusEnum.DRAFT,
        }
        data.update(overrides)

        campaign = Campaign(**data)
        db_session.add(campaign)
        await db_session.commit()
        return campaign

    return _create


@pytest.fixture
async def test_campaign(create_campaign):
    return await create_campaign()


@pytest.fixture
def mock_openai_client(monkeypatch):
    mock_client = MagicMock()
    monkeypatch.setattr(openrouter_module, "_openrouter_client", mock_client)
    return mock_client


@pytest.fixture
def mock_firecrawl_client(monkeypatch):
    mock_client = AsyncMock()
    mock_client.start_crawl = AsyncMock(return_value=MagicMock(id="test-job-id"))
    monkeypatch.setattr(firecrawl_module, "_firecrawl_client", mock_client)
    return mock_client


@pytest.fixture
async def clean_global_rate_limit(redis_client):
    key = RateLimitConfig.get_global_twilio_rate_limit_key()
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
async def clean_reflection_lock(redis_client):
    keys: list[str] = []

    def track(assistant_id):
        keys.append(f"reflection:{assistant_id}")
        return assistant_id

    yield track

    for key in keys:
        await redis_client.delete(key)


@pytest.fixture
def tool_context(assistant_config_factory):
    return ToolContext(
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id=str(uuid4()),
    )


@pytest.fixture
def tool_dispatcher(tool_context):
    with patch("src.handlers.call_helpers.tool_dispatch.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        return ToolDispatcher(ctx=tool_context)


@pytest.fixture
def call_tools_executor():
    def _factory(workspace_id=None, call_sid="CA_test", forward_phone=None, **call_overrides):
        handler = MagicMock()
        handler.call_id = "test-call-id"
        handler.update_call_messages = AsyncMock()
        handler.request_hangup = AsyncMock()
        handler.provider_ws = AsyncMock()

        handler.call = MagicMock()
        handler.call.id = uuid4()
        handler.call.workspace_id = workspace_id or uuid4()
        handler.call.call_sid = call_sid
        handler.call.direction = MagicMock(value="outgoing")
        handler.call.called_number = call_overrides.get("called_number", "+791111111111")
        handler.call.outgoing_number = call_overrides.get("outgoing_number", "+792222222222")
        handler.call.sms_sids = None

        handler.state = MagicMock()

        handler.telephony_control = AsyncMock()
        handler.telephony_control.transfer_call = AsyncMock(return_value=True)
        handler.telephony_control.send_dtmf = AsyncMock(return_value=True)
        handler.telephony_control.send_sms = AsyncMock(return_value=None)
        handler.telephony_control.terminate_call = AsyncMock(return_value=True)

        handler.assistant_config = MagicMock()
        handler.assistant_config.forward_phone_number = forward_phone

        executor = CallToolsExecutor(handler)
        return executor, handler

    return _factory


@pytest.fixture
async def calls_with_data(create_call, test_assistant):
    # ``billed_cost`` is stored as integer minor currency units
    # (kopecks for RUB). 50 / 60 / 70 kopecks sum to 180, avg 60 —
    # small round integers keep analytics assertions readable.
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
        call = await create_call(called_number=f"+123456789{i}", assistant_id=test_assistant.id, **spec)
        calls.append(call)
    return calls


@pytest.fixture
def mock_crawler_service():
    def _factory(workspace_id, page_count=3):
        mock_crawl_result = MagicMock()
        mock_crawl_result.seen_urls = set()
        mock_crawl_result.total_pages_from_api = page_count
        mock_crawl_result.pages = [MagicMock()] * page_count

        mock_instance = MagicMock()
        mock_instance.fetch_crawl_results = AsyncMock(return_value=mock_crawl_result)
        mock_instance.persist_crawl_results = AsyncMock(return_value=[])
        mock_instance.cleanup_stale_pages = AsyncMock()
        mock_instance.finalize_success = AsyncMock(return_value=(page_count, workspace_id))
        mock_instance.start_crawl = AsyncMock(return_value="fc-mock-id")

        mock_cls = MagicMock(wraps=WebsiteCrawlerService)
        mock_cls.return_value = mock_instance
        return mock_cls, mock_instance

    return _factory


@pytest.fixture
async def create_website_source(db_session, test_user):
    async def _create(owner=None, **overrides):
        target_user = owner or test_user
        data = {
            "url": "https://example.com",
            "name": "Example",
            "max_depth": 3,
            "max_pages": 100,
            "status": WebsiteSourceStatusEnum.IDLE,
            "page_count": 0,
            "workspace_id": target_user.workspace_id,
        }
        data.update(overrides)
        source = WebsiteSource(**data)
        db_session.add(source)
        await db_session.commit()
        return source

    return _create


@pytest.fixture
async def create_website_page(db_session):
    async def _create(source, **overrides):
        data = {
            "url": f"https://example.com/{uuid4().hex[:8]}",
            "path": f"/{uuid4().hex[:8]}",
            "title": "Test Page",
            "content_hash": uuid4().hex,
            "word_count": 100,
            "status": KnowledgeDocumentStatusEnum.READY,
            "website_source_id": source.id,
        }
        data.update(overrides)
        page = WebsitePage(**data)
        db_session.add(page)
        await db_session.commit()
        return page

    return _create


@pytest.fixture
async def create_billing_plan(db_session):
    async def _create(**overrides):
        data = {
            "name": "Sprout",
            "slug": f"sprout-{uuid4().hex[:8]}",
            "tier": "sprout",
            "monthly_price": 990_000,
            "yearly_price": 9_900_000,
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

    return _create


@pytest.fixture
async def test_billing_plan(create_billing_plan):
    return await create_billing_plan()


@pytest.fixture
async def create_subscription(db_session, test_user, test_billing_plan):
    """Create or replace the workspace's single Subscription row.

    ``UserService.create_user`` now auto-provisions a TRIALING row at
    signup, so a workspace always has exactly one Subscription. Tests
    that want a different shape (ACTIVE on a paid plan, PAST_DUE,
    CANCELLED) hit a UNIQUE violation if we just INSERT another.
    Instead we do an upsert: delete any existing row and insert the
    test's desired state. The fixture stays a plain model-level
    construction so tests can still override any column verbatim.
    """

    async def _create(owner=None, plan=None, **overrides):
        target_user = owner or test_user
        target_plan = plan or test_billing_plan
        now = utcnow()

        # Drop whatever signup left behind (trial sub) so the UNIQUE
        # ``workspace_id`` constraint doesn't fire.
        existing_q = await db_session.execute(
            select(Subscription).where(Subscription.workspace_id == target_user.workspace_id)
        )
        for existing in existing_q.scalars().all():
            await db_session.delete(existing)
        await db_session.flush()

        anchor_day = now.day
        interval = BillingIntervalEnum.MONTHLY
        data = {
            "workspace_id": target_user.workspace_id,
            "plan_id": target_plan.id,
            "status": SubscriptionStatusEnum.ACTIVE,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "billing_anchor_day": anchor_day,
            "billing_interval": interval,
            "current_period_start": now,
            "current_period_end": next_billing_date(anchor_day, now, interval),
        }
        data.update(overrides)
        # Enforce the production-shape invariants for TRIALING rows so
        # tests that only override ``status`` don't accidentally create
        # trial subs with a card / wall-clock expiry attached:
        #   * CHECK ``ck_subscriptions_provider_matches_status`` requires NULL provider.
        #   * Production trials have NULL ``current_period_end`` (no wall-clock expiry).
        if data["status"] == SubscriptionStatusEnum.TRIALING:
            if "payment_provider" not in overrides:
                data["payment_provider"] = None
            if "current_period_end" not in overrides:
                data["current_period_end"] = None
        sub = Subscription(**data)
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
        return payment

    return _create


@pytest.fixture
async def create_payment_method(db_session, test_user):
    async def _create(owner=None, **overrides):
        target_user = owner or test_user
        # Accept ``provider_token`` as a plaintext convenience arg and
        # seal it with the real Fernet primitive before insertion, so
        # fixtures mirror the production write path.
        plaintext_token = overrides.pop("provider_token", f"tok_{uuid4().hex[:16]}")
        crypto = get_default_crypto()
        ciphertext, key_version = crypto.encrypt_string(plaintext_token)
        data = {
            "workspace_id": target_user.workspace_id,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "provider_token_encrypted": ciphertext,
            "encryption_key_version": key_version,
            "card_last_four": "4242",
            "card_brand": "Visa",
            "card_expiry_month": 12,
            "card_expiry_year": 2028,
            "is_default": True,
        }
        data.update(overrides)
        method = PaymentMethod(**data)
        db_session.add(method)
        await db_session.flush()
        return method

    return _create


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


#: Every module that uses ``send_email`` should be listed here. Because
#: consumers do ``from src.infrastructure.email import send_email``, the
#: name is rebound in each consumer's namespace and must be patched there.
_SEND_EMAIL_CONSUMERS = (
    "src.services.email.send_email",
    "src.notifications.email.channel.send_email",
)


@pytest.fixture
def mock_send_email():
    # 1. Patch every known consumer with a shared AsyncMock that returns True.
    # 2. Patch the source itself with a tripwire: if a new consumer is added
    #    without updating ``_SEND_EMAIL_CONSUMERS``, it'll fall through to the
    #    source binding and raise here instead of silently hitting the real
    #    sender.
    mock_send = AsyncMock(return_value=True)
    tripwire = AsyncMock(
        side_effect=AssertionError(
            "Unpatched send_email consumer detected. Add the importing module "
            "to tests/conftest.py::_SEND_EMAIL_CONSUMERS so mock_send_email "
            "covers it."
        )
    )
    with ExitStack() as stack:
        for target in _SEND_EMAIL_CONSUMERS:
            stack.enter_context(patch(target, new=mock_send))
        stack.enter_context(patch("src.infrastructure.email.send_email", new=tripwire))
        yield mock_send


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
    providers_snapshot = dict(integration_registry._PROVIDERS)
    prefixes_snapshot = dict(integration_registry._TOOL_PREFIXES)
    integration_registry._PROVIDERS.clear()
    integration_registry._TOOL_PREFIXES.clear()
    yield
    integration_registry._PROVIDERS.clear()
    integration_registry._TOOL_PREFIXES.clear()
    integration_registry._PROVIDERS.update(providers_snapshot)
    integration_registry._TOOL_PREFIXES.update(prefixes_snapshot)


@pytest.fixture
def clean_notification_registry():
    # Snapshot the production channels, blank the dict so each test starts
    # from an empty registry, then restore on teardown. Tests mutate
    # ``NOTIFICATION_CHANNELS`` directly (via ``_register_fake_channel``)
    # instead of going through a register() helper.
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


def _integration_fake_tool() -> ToolDefinition:
    return ToolDefinition(
        name="yclients_book_appointment",
        description="Book an appointment in YCLIENTS.",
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
        executor_result: str | Exception | None = None,
    ) -> ProviderSpec:
        if validator_result is None:
            # Unique account id per spec instance to avoid unique-constraint
            # collisions across tests sharing the fixture.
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

        async def _executor(_ctx: IntegrationContext, _name: str, _args: dict[str, Any]) -> str:
            if isinstance(executor_result, Exception):
                raise executor_result
            return executor_result

        return ProviderSpec(
            provider=provider,
            name_i18n_key="integrations_yclients_name",
            description_i18n_key="integrations_yclients_description",
            auth_method=AuthMethod(
                type=IntegrationAuthTypeEnum.STATIC_TOKEN,
                fields=(AuthField(key="user_token", label_i18n_key="user_token", kind="secret"),),
            ),
            tool_prefix=tool_prefix,
            tools=(_integration_fake_tool(),),
            validator=_validator,
            executor=_executor,
        )

    return _make


@pytest.fixture(autouse=True)
async def _clear_rental_catalog_cache():
    # Valkey-backed rental catalog cache leaks across tests when a stubbed
    # manager in one test caches a payload the next test then sees. Purge
    # before each test; teardown is unnecessary because the next test's
    # setup will purge again.
    async with redis_context() as redis:
        async for key in redis.scan_iter(match="phone:rental:*"):
            await redis.delete(key)
    yield


class FakeNumberManager:
    def __init__(self, *, attach=None, test_result=None, detach_error=None):
        self._attach = attach
        self._test = test_result
        self._detach_error = detach_error
        self.attach_calls: list = []
        self.detach_calls: list = []
        self.test_calls: list = []

    async def attach_byoc_sip(self, spec):
        self.attach_calls.append(spec)
        if isinstance(self._attach, Exception):
            raise self._attach
        return self._attach if self._attach is not None else AttachedSipTrunk(provider_resource_id="stub-trunk-1")

    async def detach_byoc_sip(self, attached):
        self.detach_calls.append(attached)
        if self._detach_error is not None:
            raise self._detach_error

    async def test_byoc_sip(self, attached):
        self.test_calls.append(attached)
        if isinstance(self._test, Exception):
            raise self._test
        return self._test if self._test is not None else SipTestResult(succeeded=True, latency_ms=42)


class FakeCrypto:
    def encrypt_string(self, plaintext: str) -> tuple[bytes, int]:
        return (plaintext.encode("utf-8"), 1)

    def decrypt_string(self, ciphertext: bytes, version: int) -> str:
        return ciphertext.decode("utf-8")


class FakeRentalManager:
    def __init__(
        self,
        *,
        catalog=None,
        regions=None,
        attach=None,
        deactivate_error=None,
        owned=None,
    ):
        self._catalog = catalog
        self._regions = regions
        self._attach = attach
        self._deactivate_error = deactivate_error
        self._owned = owned
        self.catalog_calls: list = []
        self.regions_calls: list = []
        self.attach_calls: list = []
        self.deactivate_calls: list = []
        self.list_owned_calls: int = 0

    async def list_catalog(self, country_code):
        self.catalog_calls.append(country_code)
        return self._catalog or RentalCatalog(country_code=country_code, categories=[])

    async def list_regions(self, country_code, category_name):
        self.regions_calls.append((country_code, category_name))
        if self._regions is not None:
            return self._regions
        # Default for happy-path tests: synthesise a region matching the
        # configured ``attach`` response so the saga's pre-debit pricing
        # lookup finds something. Tests that need different pricing pass
        # ``regions=`` explicitly.
        if isinstance(self._attach, AttachedRental):
            return [
                RentalRegion(
                    region_id="1",
                    name="Default",
                    monthly_fee_minor=self._attach.monthly_fee_minor,
                    setup_fee_minor=self._attach.setup_fee_minor,
                )
            ]
        return [RentalRegion(region_id="1", name="Default", monthly_fee_minor=37000)]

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

    async def deactivate(self, attached):
        self.deactivate_calls.append(attached)
        if self._deactivate_error is not None:
            raise self._deactivate_error

    async def list_owned(self):
        self.list_owned_calls += 1
        return list(self._owned or [])


@pytest.fixture
def patch_number_manager(monkeypatch):
    def _patch(manager):
        monkeypatch.setattr("src.services.phone_number.get_number_manager", lambda _e: manager)
        return manager

    return _patch


@pytest.fixture
def patch_rental_manager(monkeypatch):
    def _patch(manager):
        monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: manager)
        return manager

    return _patch


@pytest.fixture
def fake_crypto(monkeypatch):
    crypto = FakeCrypto()
    monkeypatch.setattr("src.services.phone_number.get_default_crypto", lambda: crypto)
    return crypto
