from contextlib import nullcontext
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic_ai.models.test import TestModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.agents.kb_qualifier_agent import kb_qualifier_agent
from src.enums.assistant import FirstMessageModeEnum, YandexVoiceEnum
from src.enums.billing import SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, WorkspaceRoleEnum
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, TelephonyProviderEnum
from src.infrastructure.db import engine
from src.integrations.crypto import get_default_crypto
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.billing import BillingPlan, Subscription
from src.models.integration import IntegrationConnection
from src.models.phone_number import PhoneNumber
from src.models.team import Team
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.security.password import get_password_hash
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import FakeKnowledgeBackend
from src.utils.time_utils import utcnow
from tests._kb import require_attached_kb
from tests.e2e._benchmark_bank import BENCHMARK_KB
from tests.e2e.fake_vendor import VENDOR_HOST

COORDINATOR_NAME = "Координатор"
SPECIALIST_NAME = "Техподдержка"
SPECIALIST_DESCRIPTION = "технические проблемы, ошибки, вход в приложение"
COORDINATOR_SPECIALTY = "приём обращений, общие вопросы, маршрутизация к профильному специалисту"
SPECIALIST_SPECIALTY = "технические проблемы, ошибки входа в приложение, диагностика сбоев"
WEB_CALLER_PASSWORD = "E2eWebCall0+"


async def _seed_workspace_with_billing(db: AsyncSession) -> Workspace:
    workspace = Workspace(
        name="e2e",
        slug=f"e2e-{uuid4().hex[:8]}",
        country_code=CountryCodeEnum.RU,
        billing_currency=CurrencyEnum.RUB,
    )
    db.add(workspace)
    await db.flush()

    plan = BillingPlan(
        name="e2e-trial",
        slug=f"e2e-trial-{uuid4().hex[:8]}",
        tier="trial",
        included_minutes=1000,
        price_per_extra_minute=0,
        monthly_price=0,
        currency=CurrencyEnum.RUB,
        is_active=True,
    )
    db.add(plan)
    await db.flush()

    db.add(
        Subscription(
            workspace_id=workspace.id,
            plan_id=plan.id,
            status=SubscriptionStatusEnum.TRIALING,
            billing_anchor_day=1,
            current_period_start=utcnow(),
            usage_cycle_start=utcnow(),
            credit_balance=0,
        )
    )
    return workspace


def _assistant(workspace_id: UUID, name: str, **overrides) -> Assistant:
    defaults = {
        "workspace_id": workspace_id,
        "name": name,
        "system_prompt": "Ты — помощник.",
        "specialty": "общие вопросы",
        "voice": YandexVoiceEnum.MARINA.value,
        "first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        "first_message": "Здравствуйте!",
        "recording_enabled": False,
    }
    return Assistant(**{**defaults, **overrides})


def _active_phone(workspace_id: UUID, assistant_id: UUID, number: str) -> PhoneNumber:
    return PhoneNumber(
        workspace_id=workspace_id,
        assistant_id=assistant_id,
        phone_number=number,
        provider=TelephonyProviderEnum.LIVEKIT,
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        capabilities={"voice": True},
    )


async def _claim_number(db: AsyncSession, workspace_id: UUID, assistant_id: UUID, number: str) -> None:
    existing = await db.scalar(select(PhoneNumber).where(PhoneNumber.phone_number == number))
    if existing is None:
        db.add(_active_phone(workspace_id, assistant_id, number))
        return
    existing.workspace_id = workspace_id
    existing.assistant_id = assistant_id
    existing.status = PhoneNumberStatusEnum.ACTIVE


async def seed_dashboard_user(workspace_id: UUID) -> str:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        email = f"e2e-dash-{uuid4().hex[:8]}@alloya.ru"
        user = User(email=email, password_hash=get_password_hash(WEB_CALLER_PASSWORD), is_active=True)
        db.add(user)
        await db.flush()
        db.add(
            WorkspaceMembership(
                user_id=user.id,
                workspace_id=workspace_id,
                role=WorkspaceRoleEnum.OWNER,
                joined_at=utcnow(),
            )
        )
        await db.commit()
        return email


async def seed_inbound_assistant(number: str) -> UUID:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(workspace.id, "e2e assistant")
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)
        await db.commit()
        return workspace.id


KB_ASSISTANT_PROMPT = (
    "Ты — голосовой администратор салона красоты «Золотой локон» в Москве. "
    "Вся информация об услугах и ценах — в базе знаний: для любого такого вопроса сначала найди ответ "
    "там и отвечай ТОЛЬКО по найденному. Если в базе знаний ответа нет — честно скажи, что не знаешь. "
    "Никогда не выдумывай цены или услуги."
)
KB_ASSISTANT_KB = (
    "# Прайс-лист салона «Золотой локон»\n\n"
    "## Услуги и цены\n"
    "Женская стрижка — 1500 рублей. Мужская стрижка — 1200 рублей.\n"
    "Окрашивание в один тон — 4000 рублей, длительность 90 минут.\n"
    "Маникюр — 2000 рублей.\n\n"
    "## Чего мы не делаем\n"
    "Ботокс для волос и наращивание ресниц мы не делаем.\n"
)


async def seed_kb_assistant(number: str, recording_enabled: bool) -> tuple[UUID, UUID]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(
            workspace.id,
            "e2e kb assistant",
            system_prompt=KB_ASSISTANT_PROMPT,
            recording_enabled=recording_enabled,
        )
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)
        await db.commit()

        await _attach_price_list(db, workspace.id, assistant, KB_ASSISTANT_KB)
        return workspace.id, assistant.id


async def seed_benchmark_assistant(number: str) -> UUID:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(
            workspace.id,
            "e2e benchmark assistant",
            system_prompt=KB_ASSISTANT_PROMPT,
            recording_enabled=True,
        )
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)
        await db.commit()

        await _attach_price_list(db, workspace.id, assistant, BENCHMARK_KB)
        return workspace.id


async def seed_recording_assistant(number: str) -> UUID:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(workspace.id, "e2e recording assistant", recording_enabled=True)
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)
        await db.commit()
        return workspace.id


async def seed_escalating_assistant(number: str, forward_to: str) -> UUID:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(
            workspace.id,
            "e2e escalating assistant",
            forward_phone_number=forward_to,
            recording_enabled=True,
        )
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)
        await db.commit()
        return workspace.id


async def seed_writing_assistant(number: str) -> UUID:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(workspace.id, "e2e writing assistant")
        db.add(assistant)
        await db.flush()
        await _claim_number(db, workspace.id, assistant.id, number)

        encrypted, key_version = get_default_crypto().encrypt({"subdomain": VENDOR_HOST, "api_key": "e2e-api-key"})
        db.add(
            IntegrationConnection(
                workspace_id=workspace.id,
                provider=IntegrationProviderEnum.RETAILCRM,
                display_name="e2e retailCRM",
                external_account_id=VENDOR_HOST,
                auth_type=IntegrationAuthTypeEnum.STATIC_TOKEN,
                encrypted_credentials=encrypted,
                encryption_key_version=key_version,
                config={"subdomain": VENDOR_HOST, "site_code": "e2e"},
                status=IntegrationStatusEnum.ACTIVE,
            )
        )
        await db.commit()
        return workspace.id


@dataclass(frozen=True)
class SeededTeam:
    workspace_id: UUID
    coordinator_id: UUID
    specialist_id: UUID


SPECIALIST_ROSTER_INDEX = 1


async def seed_inbound_team(number: str) -> SeededTeam:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)

        team = Team(name="e2e team", workspace_id=workspace.id)
        db.add(team)
        await db.flush()

        coordinator = _assistant(
            workspace.id,
            COORDINATOR_NAME,
            description="приём обращений и общие вопросы",
            specialty=COORDINATOR_SPECIALTY,
            team_id=team.id,
            is_team_entry=True,
        )
        specialist = _assistant(
            workspace.id,
            SPECIALIST_NAME,
            description=SPECIALIST_DESCRIPTION,
            specialty=SPECIALIST_SPECIALTY,
            team_id=team.id,
            is_team_entry=False,
        )
        db.add_all([coordinator, specialist])
        await db.flush()

        await _claim_number(db, workspace.id, coordinator.id, number)
        await db.commit()
        return SeededTeam(workspace.id, coordinator.id, specialist.id)


async def seed_web_caller() -> tuple[UUID, UUID, str]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(workspace.id, "e2e web assistant")
        db.add(assistant)
        email = await _owner_user(db, workspace.id, "e2e-web")
        await db.commit()
        return workspace.id, assistant.id, email


async def seed_web_kb_caller() -> tuple[UUID, UUID, str]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        workspace = await _seed_workspace_with_billing(db)
        assistant = _assistant(workspace.id, "e2e web kb assistant", system_prompt=KB_ASSISTANT_PROMPT)
        db.add(assistant)
        email = await _owner_user(db, workspace.id, "e2e-web-kb")
        await db.commit()
        await _attach_price_list(db, workspace.id, assistant, KB_ASSISTANT_KB)
        return workspace.id, assistant.id, email


async def _owner_user(db: AsyncSession, workspace_id: UUID, prefix: str) -> str:
    email = f"{prefix}-{uuid4().hex[:8]}@alloya.ru"
    user = User(email=email, password_hash=get_password_hash(WEB_CALLER_PASSWORD), is_active=True)
    db.add(user)
    await db.flush()
    db.add(
        WorkspaceMembership(
            user_id=user.id,
            workspace_id=workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            joined_at=utcnow(),
        )
    )
    return email


async def _attach_price_list(db: AsyncSession, workspace_id: UUID, assistant: Assistant, price_list: str) -> None:
    payload = price_list.encode()
    service = KnowledgeService(db)
    doc = await service.upload_document(
        workspace_id=workspace_id,
        filename="price.md",
        content_type="text/markdown",
        file_data=payload,
    )
    await db.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        ),
    )
    await db.commit()
    normalization = (
        kb_qualifier_agent.override(model=TestModel(call_tools=[], custom_output_args={"links": []}))
        if isinstance(service.backend, FakeKnowledgeBackend)
        else nullcontext()
    )
    with normalization:
        await service.process_document(doc, payload)
    doc.status = KnowledgeDocumentStatusEnum.READY
    await db.commit()
    await service.link_document_to_assistant(assistant, doc)
    await db.commit()
    await db.refresh(assistant)
    await require_attached_kb(assistant.id, doc.id)
