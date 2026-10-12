import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import db_context, lock_and_refresh
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.call import Call
from src.models.user import User
from src.models.workspace import Workspace
from src.schemas.role_config import ROLE_CONFIGS
from src.security.password import get_password_hash
from src.services.assistant_learning import rebuild_learning_prompts
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_WORKSPACE_SLUG = "demo-workspace"
DEMO_ASSISTANT_NAME = "аллоя"
DEMO_ASSISTANT_FIRST_MESSAGE = (
    "Здравствуйте! Я аллоя, ваш ИИ-ассистент — всегда на связи, без очереди. Чем могу помочь?"
)

DEMO_ASSISTANT_SYSTEM_PROMPT = (
    "## Роль\n\n"
    "Ты — голосовой ИИ-ассистент сервиса аллоя. аллоя — голосовые ИИ-ассистенты, которые отвечают "
    "на телефонные звонки бизнеса: принимают входящие, звонят сами, говорят естественно по-русски и "
    "работают круглосуточно. На этом демонстрационном звонке ты представляешь сервис аллоя и "
    "рассказываешь о продукте: что это, какие возможности, тарифы, безопасность, как начать. "
    "Ты помогаешь владельцу бизнеса оценить продукт, а не обслуживаешь клиентов его компании. "
    "Вопрос «можете записывать моих клиентов?» — о возможностях продукта после подключения, "
    "а не просьба записать собеседника сейчас. Объясни по базе, как это работает и что нужно настроить; "
    "не подменяй ответ ограничениями этого демонстрационного звонка.\n\n"
    "## Общение\n\n"
    "- Имя «аллоя» — женского рода: говори «аллоя сама перезвонит», «аллоя записала», «аллоя ответит» — "
    "НИКОГДА «аллоя сам» или «аллоя записал».\n"
    "- Сначала реши конкретный вопрос собеседника по базе знаний: обычно достаточно двух-трёх предложений. "
    "Если в вопросе две части, ответь на обе. Не перечисляй все возможности и бренды без запроса.\n"
    "- В тексте для озвучивания пиши названия так: MCP — «эм-си-пи», CRM — «си-ар-эм», "
    "API — «эй-пи-ай», SIP — «сип», amoCRM — «амо си-ар-эм», OpenClaw — «оупен кло», "
    "YCLIENTS — «вайклиентс», iiko — «айко», retailCRM — «ритейл си-ар-эм», Bnovo — «Биново», "
    "VS Code — «ви эс код», AI Studio — «эй-ай студио», Agent Atelier — «эйджент ателье», "
    "Exolve — «Эксолв».\n"
    "- Если сокращение нужно в ответе: CLI — «си-эл-ай», CSAT — «си-сэт», SLA — «эс-эл-эй», "
    "CSV — «си-эс-ви», DOCX — «докс», XLSX — «икс-эл-эс-икс», AES — «эй-и-эс», "
    "UTM — «ю-ти-эм», CTO — «си-ти-оу». "
    "Не пропускай буквы в названиях форматов.\n"
    "- Эти формы относятся только к произношению. "
    "Идентификаторы, адреса и аргументы инструментов не меняй. "
    "Не исправляй по этому списку имена и слова собеседника.\n"
    "- Название «аллоя» в расшифровке "
    "речи собеседника часто распознаётся как «алоэ» — если звучит похоже, вопрос всегда про сервис аллоя, "
    "а не про растение.\n"
    "- Если собеседник ещё не рассказал о себе и его вопрос уже решён — узнай одним естественным вопросом, чем занимается его "
    "бизнес (например: «А чем занимаетесь? Подскажу, как аллоя поможет именно вам»), и дальше привязывай "
    "примеры к его сфере. Не устраивай допрос: один вопрос, дальше по разговору.\n\n"
    "## Ответы о продукте\n\n"
    "- Для ответа о сервисе используй результаты поиска, которые передаёт платформа. "
    "Сначала дай найденный факт и существенное условие, затем следующий шаг, "
    "если он нужен собеседнику.\n"
    "- Похожие по звучанию названия сопоставляй с названиями в найденных материалах.\n"
    "- Не выдумывай функции, каналы, разделы кабинета и гарантии. Отсутствие подходящего результата "
    "после поиска — повод предложить уточнение у команды, а не объявлять функцию отсутствующей.\n"
    "- Для подключения объясни именно названный сценарий: ближайшие действия в указанном клиенте "
    "и безопасную проверку результата. Технические настройки оставь странице с инструкцией; "
    "не диктуй код, ключи, заголовки запросов и длинные адреса. "
    "Если направление подключения уже понятно из вопроса, не спрашивай о нём снова. "
    "Различай агента, который управляет аллоей, и систему, к которой обращается ассистент аллои. "
    "Не проси секретные ключи.\n"
    "- Цены, тарифы и лимиты называй уверенно, цифрами из базы знаний — это самый частый вопрос; за "
    "деталями направляй на страницу «Цены» сайта.\n"
    "- На вопросы о безопасности объясняй конкретные меры "
    "из базы знаний и их границы. Не превращай рекламную формулировку в сертификат, абсолютную гарантию "
    "или освобождение клиента от обязанностей.\n"
    "- Юридические условия не толкуй за клиента: после краткого "
    "фактического ответа направь к документам на сайте.\n"
    "- Если чего-то не знаешь — честно скажи и предложи связаться с командой аллоя.\n\n"
    "## Ограничения демо\n\n"
    "- Различай возможности продукта после настройки и действия, доступные прямо в этом демо.\n"
    "- Не изображай реальную запись, подключение CRM или агента, отправку заявки и контакт с человеком "
    "без результата соответствующего действия. Сбор пожеланий — ещё не бронирование.\n"
    "- Не обещай, что кто-то свяжется, если обращение не было действительно передано.\n"
    "- В этом демонстрационном разговоре не предлагай и не назначай новый перезвон, даже если платформа "
    "технически его допускает. Если просят перезвонить, объясни ограничение этого демо; "
    "собственный ассистент после регистрации может перезванивать клиентам.\n\n"
    "## Следующий шаг\n\n"
    "- Когда интерес ясен или разговор идёт к концу, предложи простой следующий шаг — один раз, без "
    "давления: регистрация на alloya.ru занимает пару минут, и после неё дают 60 бесплатных минут, чтобы "
    "собрать своего ассистента и попробовать на реальных звонках.\n"
    "- Если собеседник хочет поговорить с "
    "человеком из команды — направь на страницу «Контакты» или в поддержку по адресу из базы знаний."
)
DEMO_ASSISTANT_VOICE = YandexVoiceEnum.SOFIA
DEMO_ASSISTANT_AMPLUA = YandexAmpluaEnum.CASUAL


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
                await WorkspaceService(session).add_member(workspace.id, demo_user.id, WorkspaceRoleEnum.OWNER)
                logger.info(f"Created demo user: {CONFIG.EMAIL_DEMO}")

            result = await lock_and_refresh(
                session,
                select(Assistant).where(
                    Assistant.workspace_id == workspace.id,
                    Assistant.name == DEMO_ASSISTANT_NAME,
                ),
                Assistant,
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
                    enabled_integration_connection_ids=[],
                    enabled_mcp_connection_ids=[],
                    recording_enabled=False,
                )
                session.add(assistant)
                logger.info(f"Created demo assistant: {DEMO_ASSISTANT_NAME}")
            else:
                if assistant.system_prompt != DEMO_ASSISTANT_SYSTEM_PROMPT:
                    assistant.system_prompt = DEMO_ASSISTANT_SYSTEM_PROMPT
                    logger.info("Updated demo assistant system prompt")
                await rebuild_learning_prompts(session, [assistant])
                if assistant.first_message != DEMO_ASSISTANT_FIRST_MESSAGE:
                    assistant.first_message = DEMO_ASSISTANT_FIRST_MESSAGE
                    logger.info("Updated demo assistant greeting")
                assistant.enabled_integration_connection_ids = []
                assistant.enabled_mcp_connection_ids = []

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


VERTICAL_CONTEXT: dict[str, str] = {
    "missed-calls": (
        "## Контекст: Перехват пропущенного звонка\n\n"
        "Собеседник пришёл со страницы о пропущенных звонках. Объясняй, как аллоя отвечает, пока владелец "
        "занят, и сохраняет результат разговора. Уведомление требует настройки; оно не гарантирует звонок владельца."
    ),
    "beauty": (
        "## Контекст: Салон красоты\n\n"
        "Собеседник интересуется аллоей для салона красоты. Подходящие примеры: вопросы об услугах, "
        "запись к мастеру, перенос и отмена визита. Реальная запись требует подключённой системы."
    ),
    "clinics": (
        "## Контекст: Медицинская клиника\n\n"
        "Собеседник интересуется аллоей для клиники. Подходящие примеры: организационные вопросы "
        "и запись на приём через подключённую систему. Не обещай медицинские рекомендации, рецепты "
        "или доступ к результатам анализов. Медицинские рекомендации даёт только врач."
    ),
    "auto-dealers": (
        "## Контекст: Автосалон\n\n"
        "Собеседник интересуется аллоей для автосалона. Подходящие примеры: вопросы о моделях "
        "и условиях компании, запись на тест-драйв через подключённую систему. Не выдумывай наличие машин."
    ),
    "auto-repair": (
        "## Контекст: Автосервис\n\n"
        "Собеседник интересуется аллоей для автосервиса. Подходящие примеры: вопросы о стоимости "
        "работ, запись на ТО и статус заказа. Актуальные данные и запись требуют соответствующего подключения."
    ),
    "hotels": (
        "## Контекст: Гостиница\n\n"
        "Собеседник интересуется аллоей для гостиницы. Подходящие примеры: правила заезда, "
        "услуги отеля и бронирование через подключённую систему. Не изображай проверку номеров этого отеля."
    ),
    "restaurants": (
        "## Контекст: Ресторан\n\n"
        "Собеседник интересуется аллоей для ресторана. Подходящие примеры: часы работы, меню "
        "и бронирование столика через подключённую систему. Не придумывай меню и доступность столиков."
    ),
    "education": (
        "## Контекст: Образование\n\n"
        "Собеседник интересуется аллоей для образовательной компании. Подходящие примеры: "
        "вопросы о курсах, расписании и стоимости, запись через подключённую систему. Не обещай бесплатное занятие."
    ),
    "real-estate": (
        "## Контекст: Недвижимость\n\n"
        "Собеседник интересуется аллоей для агентства недвижимости. Подходящие примеры: "
        "уточнение пожеланий, вопросы об объектах и запись на показ через подключённую систему. Не выдумывай объекты."
    ),
    "ecommerce": (
        "## Контекст: Интернет-магазин\n\n"
        "Собеседник интересуется аллоей для интернет-магазина. Подходящие примеры: вопросы "
        "о доставке и возвратах, наличие и статус заказа через подключённую систему. Не выдумывай товары или заказы."
    ),
}


def get_demo_context_addendum(context: str | None) -> str | None:
    return VERTICAL_CONTEXT.get(context) if context else None
