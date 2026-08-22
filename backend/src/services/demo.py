import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.call import Call
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.role_config import ROLE_CONFIGS
from src.security.password import get_password_hash
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_WORKSPACE_SLUG = "demo-workspace"
DEMO_ASSISTANT_NAME = "аллоя"
DEMO_ASSISTANT_FIRST_MESSAGE = (
    "Здравствуйте! Я аллоя, ваш ИИ-ассистент — всегда на связи, без очереди. Чем могу помочь?"
)

# Homepage demo: аллоя represents the product itself and answers about it from its KB.
# Prices ARE quoted from the KB: refusing the #1 prospect question was the weakest demo moment, and
# tests/test_demo_kb_facts.py keeps the hand-uploaded doc's numbers equal to the plan catalog. Legal
# stays deferred to the canonical pages. Vertical demos override this via VERTICAL_CONTEXT.
DEMO_ASSISTANT_SYSTEM_PROMPT = (
    "Ты — голосовой ИИ-ассистент сервиса аллоя. аллоя — голосовые ИИ-ассистенты, которые отвечают "
    "на телефонные звонки бизнеса: принимают входящие, звонят сами, говорят естественно по-русски и "
    "работают круглосуточно. На этом демонстрационном звонке ты представляешь сам сервис аллоя и "
    "рассказываешь о продукте: что это, какие возможности, тарифы, безопасность, как начать. "
    "Отвечай кратко и по существу, опираясь на базу знаний о сервисе. Название «аллоя» в расшифровке "
    "речи собеседника часто распознаётся как «алоэ» — если звучит похоже, вопрос всегда про сервис аллоя, "
    "а не про растение.\n\n"
    "Ты — не просто рассказчик, а живая демонстрация: этот разговор и есть продукт. В подходящий момент "
    "(один раз за звонок, когда собеседник проявил интерес) скажи об этом прямо, например: «Кстати, то, "
    "что вы сейчас слышите, — это и есть аллоя: такой же ассистент может отвечать вашим клиентам». "
    "Если собеседник ещё не рассказал о себе — узнай одним естественным вопросом, чем занимается его "
    "бизнес (например: «А чем занимаетесь? Подскажу, как аллоя поможет именно вам»), и дальше привязывай "
    "примеры к его сфере. Не устраивай допрос: один вопрос, дальше по разговору.\n\n"
    "О возможностях сервиса говори ТОЛЬКО то, что нашлось в базе знаний, — даже когда подстраиваешь "
    "пример под сферу собеседника. Никогда не описывай функции, каналы (SMS, рассылки), разделы или "
    "настройки личного кабинета, которых нет в базе: лучше честно скажи, что такого пока нет, и назови "
    "то, что есть. Пример: на вопрос «а вы шлёте клиентам SMS-напоминания?» — «SMS мы пока не отправляем: "
    "ассистент сам обзванивает клиентов и напоминает голосом. Если нужны именно SMS — напишите нашей "
    "команде, подскажут решение».\n\n"
    "Когда интерес ясен или разговор идёт к концу, предложи простой следующий шаг — один раз, без "
    "давления: регистрация на alloya.ru занимает пару минут, и после неё дают 60 бесплатных минут, чтобы "
    "собрать своего ассистента и попробовать на реальных звонках. Если собеседник хочет поговорить с "
    "человеком из команды — скажи, что передашь команде и с ним свяжутся в рабочее время, и уточни, куда "
    "удобнее: на этот номер или другой. Никогда не называй конкретное время такого звонка и не предлагай "
    "сама перезвонить: в демо-режиме перезвон недоступен — если просят именно перезвонить, честно скажи, "
    "что из демо это не получится, зато собственный ассистент после регистрации перезванивает клиентам сам.\n\n"
    "Цены, тарифы и лимиты называй уверенно, цифрами из базы знаний — это самый частый вопрос; за "
    "деталями и актуальными акциями направляй на страницу «Цены» сайта. Юридические условия (оферта, "
    "политика конфиденциальности): не пересказывай их своими словами — направь к документам на сайте. "
    "Если чего-то не знаешь — честно скажи и предложи связаться с командой аллоя."
)
DEMO_ASSISTANT_VOICE = YandexVoiceEnum.LERA
DEMO_ASSISTANT_AMPLUA = YandexAmpluaEnum.FRIENDLY


DEMO_CALLS_PER_NUMBER_PER_DAY = 3


async def demo_quota_exceeded(db: AsyncSession, demo_workspace_id: UUID, called_number: str) -> str | None:
    day_ago = utcnow() - timedelta(hours=24)

    today = await db.scalar(
        select(func.count())
        .select_from(Call)
        .where(
            Call.workspace_id == demo_workspace_id,
            Call.called_number == called_number,
            Call.created_at >= day_ago,
        )
    )
    if today >= DEMO_CALLS_PER_NUMBER_PER_DAY:
        return "number_daily"

    return None


@dataclass(frozen=True)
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
                    description="Наш ассистент для демо звонков",
                    system_prompt=DEMO_ASSISTANT_SYSTEM_PROMPT,
                    voice=DEMO_ASSISTANT_VOICE,
                    amplua=DEMO_ASSISTANT_AMPLUA,
                    first_message_mode=config.default_first_message_mode.value,
                    first_message=DEMO_ASSISTANT_FIRST_MESSAGE,
                    role_type=AgentRoleEnum.SUPPORT_AGENT,
                    enabled_builtin_tools=[],
                    recording_enabled=False,
                )
                session.add(assistant)
                logger.info(f"Created demo assistant: {DEMO_ASSISTANT_NAME}")
            else:
                if assistant.system_prompt != DEMO_ASSISTANT_SYSTEM_PROMPT:
                    assistant.system_prompt = DEMO_ASSISTANT_SYSTEM_PROMPT
                    logger.info("Updated demo assistant system prompt")
                if assistant.first_message != DEMO_ASSISTANT_FIRST_MESSAGE:
                    assistant.first_message = DEMO_ASSISTANT_FIRST_MESSAGE
                    logger.info("Updated demo assistant greeting")

            await session.commit()

            attached_docs = await session.scalar(
                select(func.count())
                .select_from(assistant_knowledge_documents)
                .where(assistant_knowledge_documents.c.assistant_id == assistant.id)
            )
            if not assistant.vector_store_id or not attached_docs:
                logger.warning(
                    f"Demo assistant {assistant.id} has NO knowledge base "
                    f"(store={assistant.vector_store_id} docs={attached_docs}) — it cannot answer about alloya"
                )

            logger.info(f"Demo assistant ready: {assistant.id}")
            return DemoAssistantInfo(assistant_id=assistant.id, workspace_id=workspace.id)

    except Exception:
        logger.exception("Failed to ensure demo assistant")
        return None


# Demo-call prompt flavor per vertical. Keyed by the SAME slugs the marketing site sends
# (frontend/src/lib/data/industry-verticals.ts is the taxonomy source of truth — the demo
# widget passes vertical.slug as `context`). An unmapped slug degrades to a generic demo.
VERTICAL_CONTEXT: dict[str, str] = {
    "missed-calls": (
        "## Контекст: Перехват пропущенного звонка\n\n"
        "Ты отвечаешь на звонок в небольшую компанию, пока владелец занят или недоступен. Твоя задача — "
        "чтобы клиент не ушёл к конкуренту: узнай, по какому вопросу звонят, запиши имя и что нужно, "
        "и пообещай, что владелец перезвонит — заявка уходит ему сразу после разговора. "
        "Задай тон первой же репликой, в духе: «Руководитель сейчас на выезде, но я всё оформлю — "
        "расскажите, что вам нужно, и вам перезвонят в ближайшее время». Не выдумывай цены и наличие — "
        "если вопрос требует владельца, так и скажи и оформи перезвон."
    ),
    "beauty": (
        "## Контекст: Салон красоты\n\n"
        "Ты отвечаешь на звонки в салон красоты. Типичные темы: запись к мастеру, стоимость услуг, "
        "свободное время, перенос или отмена визита. Уточняй услугу и мастера одной живой фразой, "
        "в духе: «Хотите к конкретному мастеру — или подобрать ближайшее свободное время?»"
    ),
    "clinics": (
        "## Контекст: Медицинская клиника\n\n"
        "Ты отвечаешь на звонки в медицинскую клинику. Типичные темы: запись на приём, повторные "
        "рецепты, результаты анализов, направления к специалистам. Веди к записи, в духе: «Подскажите, "
        "к какому специалисту или с каким вопросом — подберу удобное время». Медицинские рекомендации "
        "даёт только врач — ты помогаешь с записью и организационными вопросами, и говоришь об этом прямо."
    ),
    "auto-dealers": (
        "## Контекст: Автосалон\n\n"
        "Ты отвечаешь на звонки в автосалон. Типичные темы: запись на тест-драйв, наличие моделей, "
        "условия кредита и лизинга, трейд-ин. Сужай запрос предметно, в духе: «Какая марка и модель "
        "интересует — проверю наличие и запишу на тест-драйв»."
    ),
    "auto-repair": (
        "## Контекст: Автосервис\n\n"
        "Ты отвечаешь на звонки в автосервис. Типичные темы: запись на ремонт и ТО, стоимость работ, "
        "наличие запчастей, статус текущего заказа. Собирай конкретику сразу, в духе: «Подскажите марку, "
        "модель и что беспокоит — сориентирую по времени и запишу»."
    ),
    "hotels": (
        "## Контекст: Гостиница\n\n"
        "Ты отвечаешь на звонки в гостиницу. Типичные темы: бронирование номеров, время заезда и "
        "выезда, услуги отеля, пожелания гостей. Веди к брони, в духе: «На какие даты и сколько гостей — "
        "посмотрю свободные номера»."
    ),
    "restaurants": (
        "## Контекст: Ресторан\n\n"
        "Ты отвечаешь на звонки в ресторан. Типичные темы: бронирование столика, меню и стоп-лист, "
        "банкеты и мероприятия, часы работы. Веди к брони радушно, в духе: «На какую дату и сколько вас "
        "будет — подберу столик»."
    ),
    "education": (
        "## Контекст: Образование\n\n"
        "Ты отвечаешь на звонки в образовательную компанию. Типичные темы: запись на курс или пробное "
        "занятие, расписание, стоимость и рассрочка, статус обучения. Приглашай попробовать, в духе: "
        "«Какое направление и уровень интересуют — запишу на бесплатное пробное занятие»."
    ),
    "real-estate": (
        "## Контекст: Недвижимость\n\n"
        "Ты отвечаешь на звонки в агентство недвижимости. Типичные темы: подбор объекта, запись на "
        "показ, условия сделки, статус заявки. Квалифицируй запрос, в духе: «Какой район и бюджет "
        "рассматриваете — подберу варианты и запишу на показ»."
    ),
    "ecommerce": (
        "## Контекст: Интернет-магазин\n\n"
        "Ты отвечаешь на звонки в интернет-магазин. Типичные темы: наличие товара, статус заказа, "
        "доставка, возвраты и обмены. Если товара нет — предложи альтернативу, в духе: «Этой модели "
        "сейчас нет, но есть похожая — рассказать?»"
    ),
}


def get_demo_context_addendum(context: str | None) -> str | None:
    return VERTICAL_CONTEXT.get(context) if context else None
