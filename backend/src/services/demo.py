import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum
from src.enums.common import LanguageEnum, WorkspaceRoleEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.role_config import ROLE_CONFIGS
from src.security.password import get_password_hash
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_WORKSPACE_SLUG = "demo-workspace"
DEMO_ASSISTANT_NAME = "Alloya"


@dataclass
class DemoAssistantInfo:
    assistant_id: UUID
    workspace_id: UUID


async def ensure_demo_assistant() -> DemoAssistantInfo | None:
    try:
        async with db_context() as session:
            result = await session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))
            workspace = result.scalar_one_or_none()

            if not workspace:
                workspace = Workspace(name=DEMO_WORKSPACE_NAME, slug=DEMO_WORKSPACE_SLUG)
                session.add(workspace)
                await session.flush()
                logger.info(f"Created demo workspace: {workspace.id}")

            result = await session.execute(select(User).where(User.email == CONFIG.EMAIL_DEMO))
            demo_user = result.scalar_one_or_none()

            if not demo_user:
                demo_user = User(
                    email=CONFIG.EMAIL_DEMO,
                    password_hash=get_password_hash("DemoPass0+"),
                    is_active=True,
                )
                session.add(demo_user)
                await session.flush()
                session.add(
                    WorkspaceMembership(
                        user_id=demo_user.id,
                        workspace_id=workspace.id,
                        role=WorkspaceRoleEnum.OWNER,
                        joined_at=utcnow(),
                    )
                )
                logger.info(f"Created demo user: {CONFIG.EMAIL_DEMO}")

            result = await session.execute(
                select(Assistant).where(
                    Assistant.workspace_id == workspace.id,
                    Assistant.name == DEMO_ASSISTANT_NAME,
                )
            )
            assistant = result.scalar_one_or_none()

            if not assistant:
                config = ROLE_CONFIGS[AgentRoleEnum.SUPPORT_AGENT]
                assistant = Assistant(
                    workspace_id=workspace.id,
                    name=DEMO_ASSISTANT_NAME,
                    description="Alloya - auto-provisioned demo assistant for website demo calls",
                    system_prompt=config.default_prompt,
                    llm_model=DEFAULT_REALTIME_MODEL,
                    voice=config.default_voice.value,
                    language=LanguageEnum.RU,
                    temperature=config.default_temperature,
                    vad_mode=config.default_vad_mode,
                    silence_timeout_seconds=30,
                    max_duration_seconds=180,
                    first_message_mode=config.default_first_message_mode.value,
                    first_message=config.default_first_message,
                    voicemail_detection=False,
                    voicemail_action=config.default_voicemail_action.value,
                    role_type=AgentRoleEnum.SUPPORT_AGENT,
                    enabled_builtin_tools=[],
                    recording_enabled=False,
                )
                session.add(assistant)
                logger.info(f"Created demo assistant: {DEMO_ASSISTANT_NAME}")

            await session.commit()

            logger.info(f"Demo assistant ready: {assistant.id}")
            return DemoAssistantInfo(assistant_id=assistant.id, workspace_id=workspace.id)

    except Exception:
        logger.exception("Failed to ensure demo assistant")
        return None


VERTICAL_CONTEXT: dict[str, str] = {
    "kliniki": (
        "## Контекст: Медицинская клиника\n\n"
        "Вы отвечаете на звонки в медицинскую клинику. "
        "Типичные темы: запись на приём, повторные рецепты, "
        "результаты анализов, направления к специалистам. "
        "Обращайтесь на «вы», будьте внимательны и напоминайте, "
        "что медицинские рекомендации может давать только врач."
    ),
    "masterskie": (
        "## Контекст: Ремонтные и строительные услуги\n\n"
        "Вы отвечаете на звонки в компанию по ремонту и строительству. "
        "Типичные темы: запись мастера, запрос сметы, "
        "срочный ремонт, статус текущих заказов. "
        "Будьте конкретны. Уточняйте адрес и описание проблемы."
    ),
    "nedvizhimost": (
        "## Контекст: Управление недвижимостью\n\n"
        "Вы отвечаете на звонки в управляющую компанию. "
        "Типичные темы: заявки на ремонт, вопросы жильцов, "
        "отопление и ЖКУ, вопросы по договору аренды. "
        "Будьте профессиональны, фиксируйте номер квартиры и суть обращения."
    ),
    "oteli": (
        "## Контекст: Гостиницы и гостеприимство\n\n"
        "Вы отвечаете на звонки в гостиницу. "
        "Типичные темы: бронирование номеров, время заезда/выезда, "
        "услуги отеля, особые пожелания гостей. "
        "Будьте приветливы. Уточняйте даты приезда и предпочтения."
    ),
    "strakhovanie": (
        "## Контекст: Страхование\n\n"
        "Вы отвечаете на звонки в страховую компанию. "
        "Типичные темы: вопросы по полисам, оформление убытков, "
        "условия покрытия, информация о страховых взносах. "
        "Будьте точны и уверены. Уточняйте номер полиса в начале разговора."
    ),
    "nalogovye": (
        "## Контекст: Налоговое консультирование\n\n"
        "Вы отвечаете на звонки в налоговую консалтинговую компанию. "
        "Типичные темы: запись на консультацию, сроки сдачи документов, "
        "статус декларации, вопросы по оплате. "
        "Будьте профессиональны и соблюдайте конфиденциальность."
    ),
    "roznitsa": (
        "## Контекст: Розничная торговля\n\n"
        "Вы отвечаете на звонки в магазин. "
        "Типичные темы: наличие товара, часы работы, "
        "статус заказа, возвраты и обмены, доставка. "
        "Будьте дружелюбны. Предлагайте альтернативы, если товара нет в наличии."
    ),
    "avtosalony": (
        "## Контекст: Автосалон\n\n"
        "Вы отвечаете на звонки в автосалон. "
        "Типичные темы: запись на тест-драйв, сервисное обслуживание, "
        "наличие запчастей, вопросы по кредиту и лизингу. "
        "Будьте компетентны. Уточняйте марку и модель автомобиля."
    ),
    "energetika": (
        "## Контекст: Энергоснабжение\n\n"
        "Вы отвечаете на звонки в энергоснабжающую компанию. "
        "Типичные темы: передача показаний счётчиков, вопросы по оплате, "
        "смена тарифа, сообщения об авариях, вопросы по договору. "
        "Будьте терпеливы. Уточняйте лицевой счёт или номер счётчика."
    ),
}


def get_demo_context_addendum(context: str | None) -> str | None:
    return VERTICAL_CONTEXT.get(context) if context else None


DEMO_LOCALE_OVERRIDES: dict[LanguageEnum, dict[str, str]] = {
    LanguageEnum.RU: {
        "first_message": "Здравствуйте! Я аллоя, ваш ИИ-ассистент — всегда на связи, без очереди. Чем могу помочь?",
        "recording_consent_message": "Этот звонок может быть записан в целях контроля качества.",
    },
    LanguageEnum.EN: {
        "first_message": "Hello! I'm Alloya, your AI assistant — always available, no hold queue. How can I help you?",
        "recording_consent_message": "This call may be recorded for quality assurance purposes.",
    },
}


def get_demo_locale_overrides(language: LanguageEnum) -> dict[str, str] | None:
    return DEMO_LOCALE_OVERRIDES.get(language)
