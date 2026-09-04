import asyncio
import io
import random
import shutil
import subprocess
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from src.enums.assistant import AgentRoleEnum, BuiltinToolEnum, YandexVoiceEnum, default_amplua_for_voice
from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.campaign import CallPurposeEnum, CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import CurrencyEnum, LanguageEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    SpeakerEnum,
    TelephonyProviderEnum,
)
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import AUDIO
from src.infrastructure.db import async_session_maker, engine
from src.infrastructure.storage import close_storage, init_storage, recording_storage_key, save_file
from src.models.assistant import Assistant
from src.models.billing import BillingPlan, Payment, Subscription
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.knowledge_document import KnowledgeDocument
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from src.models.team import Team
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.call import AssistantConfig
from src.schemas.role_config import ROLE_CONFIGS
from src.services.campaign import CampaignService
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.user import UserService
from src.utils.time_utils import utcnow


async def _demo_minute_rate(session) -> int:
    rate = (
        await session.execute(select(BillingPlan.price_per_extra_minute).where(BillingPlan.slug == "tree"))
    ).scalar_one_or_none()
    return rate or 0


def _demo_billed_cost(duration_seconds: int, minute_rate_minor: int) -> int:
    return duration_seconds * minute_rate_minor // 60


DEMO_WALLET_TOPUP_MINOR = 500_000

ATTESTED_CAMPAIGN_STATUSES = {
    CampaignStatusEnum.RUNNING,
    CampaignStatusEnum.SCHEDULED,
    CampaignStatusEnum.COMPLETED,
}

NUM_CALLS = 90  # ~60 days of SMB volume; several pages at 20 per page
NUM_ASSISTANTS = 8  # the named role-based assistants — keeps assistant/call ratios believable

# Load test audio file for seeding recordings.
TEST_AUDIO_PATH = Path(__file__).parent.parent / "tests" / "test-audio.mp3"
TEST_AUDIO_DATA: bytes | None = None
TEST_AUDIO_PEAKS: list[float] | None = None
TEST_AUDIO_DURATION: float | None = None

if TEST_AUDIO_PATH.exists():
    TEST_AUDIO_DATA = TEST_AUDIO_PATH.read_bytes()
    print(f"Loaded test audio file: {len(TEST_AUDIO_DATA)} bytes")

    # Decode MP3 → PCM16 to compute peaks for seed data.
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        try:
            result = subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    "pipe:0",
                    "-f",
                    "s16le",
                    "-ar",
                    "8000",
                    "-ac",
                    "1",
                    "pipe:1",
                ],
                input=TEST_AUDIO_DATA,
                capture_output=True,
                check=True,
            )
            pcm_data = result.stdout
            TEST_AUDIO_DURATION = len(pcm_data) / (8000 * 2)

            TEST_AUDIO_PEAKS = CallRecorder.compute_peaks(pcm_data, AUDIO.WAVEFORM_PEAKS)
            print(f"  Computed {len(TEST_AUDIO_PEAKS)} peaks, duration: {TEST_AUDIO_DURATION:.1f}s")
        except Exception as e:
            print(f"  Warning: Could not compute peaks from test audio: {e}")


def _build_role_based_assistant(
    role: AgentRoleEnum,
    name: str,
    description: str | None = None,
    language: LanguageEnum = LanguageEnum.RU,
    voice: str | None = None,
) -> dict:
    """Build an assistant config from a role, using role defaults."""
    config = ROLE_CONFIGS[role]
    return {
        "name": name,
        "description": description or config.description,
        "system_prompt": config.default_prompt,
        "voice": voice or config.default_voice.value,
        "amplua": default_amplua_for_voice(YandexVoiceEnum(voice or config.default_voice.value)),
        "first_message_mode": config.default_first_message_mode.value,
        "first_message": config.default_first_message,
        "recording_enabled": False,
        "role_type": role.value,
        "enabled_builtin_tools": [t.value for t in config.default_enabled_builtin_tools],
        "forward_phone_number": (
            "+74950000000" if BuiltinToolEnum.TRANSFER in config.default_enabled_builtin_tools else None
        ),
    }


MOCK_ASSISTANTS = [
    _build_role_based_assistant(
        role=AgentRoleEnum.SUPPORT_AGENT,
        name="Алексей из поддержки",
        description="Входящие обращения клиентов и поддержка",
        voice="zahar",  # м
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SUPPORT_AGENT,
        name="Ольга из справочной",
        description="Консультации по тарифам, доставке и возвратам",
        voice="alena",  # ж
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SALES_AGENT,
        name="Мария из продаж",
        description="Исходящие звонки по продажам",
        voice="marina",  # ж
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SALES_AGENT,
        name="Дмитрий из отдела продаж",
        description="Холодные звонки и отработка заявок с сайта",
        voice="zahar",  # м
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SATISFACTION_AGENT,
        name="Нина из отдела качества",
        description="Опросы удовлетворённости, сбор NPS и обратной связи",
        voice="jane",  # ж
    ),
    # Квалификация лидов
    _build_role_based_assistant(
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        name="Иван из квалификации",
        description="Квалификация входящих лидов и сбор ключевой информации",
        voice="ermil",  # м
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.REACTIVATION_AGENT,
        name="Агент реактивации",
        description="Возврат неактивных клиентов и актуализация контактов",
        voice="omazh",  # ж
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.CUSTOM,
        name="Пользовательский ассистент",
        description="Полностью настраиваемый агент под сценарий заказчика",
        voice="alexander",  # м
    ),
]

MOCK_MESSAGES = [
    [
        {"speaker": "caller", "message": "Здравствуйте, у меня вопрос по моему заказу."},
        {"speaker": "assistant", "message": "Добрый день, слушаю. Подскажите, пожалуйста, номер заказа."},
        {"speaker": "caller", "message": "Да, он 45821."},
        {
            "speaker": "assistant",
            "message": "Спасибо. Вижу, ваш заказ вчера передан в доставку, ожидаемая дата получения — пятница.",
        },
        {"speaker": "caller", "message": "Отлично, спасибо большое!"},
        {"speaker": "assistant", "message": "Пожалуйста. Могу ли ещё чем-то помочь?"},
        {"speaker": "caller", "message": "Нет, это всё. До свидания!"},
        {"speaker": "assistant", "message": "Спасибо за звонок, хорошего дня!"},
    ],
    [
        {"speaker": "caller", "message": "Здравствуйте, у меня вопрос по последней квитанции."},
        {
            "speaker": "assistant",
            "message": "Конечно, с удовольствием помогу. Назовите, пожалуйста, номер лицевого счёта или телефон.",
        },
        {"speaker": "caller", "message": "Лицевой 789456."},
        {
            "speaker": "assistant",
            "message": "Спасибо. Вижу квитанцию за пятнадцатое января. Что именно уточнить?",
        },
        {"speaker": "caller", "message": "Там есть строка, которую я не понимаю."},
        {"speaker": "assistant", "message": "Не беспокойтесь, сейчас разъясню. Какая именно строка?"},
        {"speaker": "caller", "message": "Сервисный сбор — сто двадцать рублей."},
        {
            "speaker": "assistant",
            "message": "Это ежемесячная плата за премиальное обслуживание. Оно у вас подключено с марта. Что-то ещё уточнить?",
        },
    ],
    [
        {"speaker": "caller", "message": "Добрый день, хотел уточнить по возврату недавнего заказа."},
        {
            "speaker": "assistant",
            "message": "Здравствуйте. Помогу. Назовите, пожалуйста, номер заказа.",
        },
        {"speaker": "caller", "message": "Номер 67890."},
        {
            "speaker": "assistant",
            "message": "Благодарю. Вижу: возврат оформлен вчера, средства поступят на карту в течение пяти рабочих дней.",
        },
        {"speaker": "caller", "message": "А трек-номер для возврата можно?"},
        {
            "speaker": "assistant",
            "message": "Конечно. Отправляю трек-номер СДЭК в СМС на номер, с которого вы звоните.",
        },
        {"speaker": "caller", "message": "Отлично, спасибо!"},
        {"speaker": "assistant", "message": "Пожалуйста. Ещё чем-то помочь?"},
        {"speaker": "caller", "message": "Нет, всё понятно. До свидания."},
        {"speaker": "assistant", "message": "Всего доброго!"},
    ],
    [
        {
            "speaker": "assistant",
            "message": "Добрый день! Меня зовут Мария, компания аллоя. Удобно ли говорить минуту? Коротко расскажу, как мы помогаем компаниям обрабатывать входящие звонки.",
        },
        {"speaker": "caller", "message": "Да, пару минут есть. Что вы предлагаете?"},
        {
            "speaker": "assistant",
            "message": "Мы подключаем голосового ассистента, который принимает до сорока процентов звонков без оператора. Сейчас у вас колл-центр внутри компании?",
        },
        {"speaker": "caller", "message": "Да, своя небольшая команда. Но расходы растут."},
        {
            "speaker": "assistant",
            "message": "Понимаю, часто слышим это. Наш ассистент закрывает типовые запросы, а операторы занимаются только сложными. Удобно ли будет пятнадцатиминутное демо?",
        },
        {"speaker": "caller", "message": "Интересно. Можете сначала прислать материалы?"},
        {
            "speaker": "assistant",
            "message": "Конечно, вышлю кейсы и презентацию сегодня. На какую почту удобно прислать?",
        },
        {"speaker": "caller", "message": "Пишите на ivanov собака example точка ru."},
        {
            "speaker": "assistant",
            "message": "Записала: ivanov собака example точка ru. Отправлю в течение часа. Вторник или среда следующей недели удобнее для короткого звонка?",
        },
    ],
    [
        {
            "speaker": "assistant",
            "message": "Здравствуйте! Это Дмитрий из Аллои. Буквально две минуты — расскажу, как снизить нагрузку на колл-центр. Удобно сейчас говорить?",
        },
        {"speaker": "caller", "message": "Здравствуйте. А о чём именно речь?"},
        {
            "speaker": "assistant",
            "message": "Мы помогаем сокращать расходы на поддержку до сорока процентов за счёт голосового ассистента. Обрабатываете входящие обращения сейчас своими силами?",
        },
        {"speaker": "caller", "message": "Да, но ресурсов не хватает."},
        {
            "speaker": "assistant",
            "message": "Как раз типичная ситуация. Наш ассистент берёт рутину на себя. Рассмотрите короткую презентацию?",
        },
        {"speaker": "caller", "message": "Возможно. Пришлите сначала материалы."},
        {"speaker": "assistant", "message": "Хорошо! На какой email отправить?"},
    ],
    [
        {
            "speaker": "assistant",
            "message": "Здравствуйте! Это Нина из компании аллоя. Звоним уточнить ваши впечатления после недавнего обращения. Найдётся пара минут?",
        },
        {"speaker": "caller", "message": "Да, можно."},
        {"speaker": "assistant", "message": "Прекрасно. Как прошло общение с нашей поддержкой?"},
        {"speaker": "caller", "message": "Вообще хорошо. Оператор помог разобраться."},
        {"speaker": "assistant", "message": "Рада слышать! Что понравилось особенно?"},
        {"speaker": "caller", "message": "Быстро решили вопрос и перезвонили на следующий день."},
        {
            "speaker": "assistant",
            "message": "Замечательно. По шкале от одного до десяти — насколько вероятно, что порекомендуете нас коллегам?",
        },
        {"speaker": "caller", "message": "Девять поставлю."},
        {
            "speaker": "assistant",
            "message": "Спасибо за высокую оценку! Что можно улучшить, чтобы было десять?",
        },
        {"speaker": "caller", "message": "Может, быстрее первый отклик, а в целом всё устраивает."},
        {"speaker": "assistant", "message": "Очень ценная обратная связь. Благодарю за уделённое время!"},
    ],
    [
        {
            "speaker": "assistant",
            "message": "Добрый день! Это Нина из Аллои. Звоним по вашей недавней покупке — удобно сейчас?",
        },
        {"speaker": "caller", "message": "Да, удобно."},
        {"speaker": "assistant", "message": "Спасибо. Как впечатления от работы с менеджером?"},
        {"speaker": "caller", "message": "Хорошо, всё грамотно объяснили."},
        {
            "speaker": "assistant",
            "message": "Приятно слышать. От одного до десяти, насколько вероятно порекомендуете нас?",
        },
        {"speaker": "caller", "message": "Поставлю восемь."},
        {"speaker": "assistant", "message": "Спасибо! Что стоит улучшить, чтобы было выше?"},
        {"speaker": "caller", "message": "Время ожидания на линии можно бы сократить."},
        {"speaker": "assistant", "message": "Записала. Спасибо вам за обратную связь!"},
    ],
    [
        {
            "speaker": "assistant",
            "message": "Здравствуйте. Компания аллоя, звоним для уточнения контактных данных по вашему договору. Удобно сейчас?",
        },
        {"speaker": "caller", "message": "Да, слушаю."},
        {
            "speaker": "assistant",
            "message": "Спасибо. Для идентификации назовите, пожалуйста, последние четыре цифры лицевого счёта.",
        },
        {"speaker": "caller", "message": "Четыре-пять-шесть-семь."},
        {
            "speaker": "assistant",
            "message": "Благодарю. Нужно обновить электронную почту для уведомлений. Какой адрес использовать?",
        },
        {"speaker": "caller", "message": "Пишите: sidorov собака example точка ru."},
        {
            "speaker": "assistant",
            "message": "Повторяю: sidorov собака example точка ru. Всё верно?",
        },
        {"speaker": "caller", "message": "Да, всё верно."},
        {
            "speaker": "assistant",
            "message": "Отлично, данные обновлены. Ещё чем-то могу помочь?",
        },
    ],
    [
        {
            "speaker": "assistant",
            "message": "Здравствуйте! Это голосовой ассистент аллоя, звоним для приёма показаний электросчётчика. Найдётся минута?",
        },
        {"speaker": "caller", "message": "Здравствуйте, да. Как раз хочу передать показания."},
        {"speaker": "assistant", "message": "Отлично. Назовите, пожалуйста, номер лицевого счёта."},
        {"speaker": "caller", "message": "Четыре-пять-шесть-семь-восемь-девять-ноль."},
        {"speaker": "assistant", "message": "Благодарю. Какие показания на текущий момент?"},
        {"speaker": "caller", "message": "Двенадцать тысяч триста сорок пять киловатт-часов."},
        {
            "speaker": "assistant",
            "message": "Повторяю: двенадцать тысяч триста сорок пять киловатт-часов. Верно?",
        },
        {"speaker": "caller", "message": "Да, всё правильно."},
        {
            "speaker": "assistant",
            "message": "Замечательно. Показания зафиксированы. Что-то ещё?",
        },
        {"speaker": "caller", "message": "Нет, это всё. Спасибо!"},
        {"speaker": "assistant", "message": "Всего доброго, до свидания!"},
    ],
    # QA — проверка системы
    [
        {
            "speaker": "assistant",
            "message": "Здравствуйте. Это тестовый звонок для проверки работоспособности системы. Можно провести короткую верификацию?",
        },
        {"speaker": "caller", "message": "Да, пожалуйста."},
        {"speaker": "assistant", "message": "Спасибо. Подтвердите, что хорошо меня слышите."},
        {"speaker": "caller", "message": "Да, слышу отчётливо."},
        {"speaker": "assistant", "message": "Отлично. Назовите любое трёхзначное число для теста качества аудио."},
        {"speaker": "caller", "message": "Четыреста двадцать семь."},
        {"speaker": "assistant", "message": "Я услышал четыреста двадцать семь. Верно?"},
        {"speaker": "caller", "message": "Да, верно."},
        {"speaker": "assistant", "message": "Все шаги верификации пройдены. Спасибо за участие. До свидания."},
    ],
]

# Demo caller numbers. A random +79XXXXXXXXX collides with a real subscriber, and these rows end up
# in marketing screenshots — patterned bodies in the +7 999 range read as placeholders, not people.
DEMO_CALLER_NUMBERS = [
    "+79990010001",
    "+79990010002",
    "+79990010003",
    "+79990020001",
    "+79990020002",
    "+79990020003",
    "+79990030001",
    "+79990030002",
    "+79990030003",
    "+79990040001",
    "+79990040002",
    "+79990040003",
]

# Enums for random data generation.
# ~5% errors: enough to show the error badge exists without making the product look broken.
CALL_STATUSES = [CallStatusEnum.COMPLETED] * 19 + [CallStatusEnum.ERROR]

CALL_DIRECTIONS = [
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.INCOMING,
]


MOCK_MESSAGES.append(
    [
        {"speaker": "assistant", "message": "Добрый день! Это Антон из магазина «Северный ветер». Удобно говорить?"},
        {"speaker": "caller", "message": "Здравствуйте. Ну, пара минут есть."},
        {
            "speaker": "assistant",
            "message": "Спасибо! Вы давно у нас ничего не заказывали, и мы подготовили для вас персональную скидку десять процентов на следующий заказ. Промокод действует две недели.",
        },
        {"speaker": "caller", "message": "О, неплохо. А на технику она тоже распространяется?"},
        {
            "speaker": "assistant",
            "message": "Да, на весь каталог, включая крупную бытовую технику. Прислать промокод в СМС на этот номер?",
        },
        {"speaker": "caller", "message": "Давайте, пришлите."},
        {"speaker": "assistant", "message": "Отправил. Хорошего дня и будем рады видеть вас снова!"},
        {"speaker": "caller", "message": "Спасибо, до свидания."},
    ]
)

MOCK_MESSAGES.append(
    [
        {
            "speaker": "caller",
            "message": "Здравствуйте. Я уже третий раз звоню по поводу заказа 44102, он должен был приехать неделю назад!",
        },
        {
            "speaker": "assistant",
            "message": "Здравствуйте. Понимаю ваше недовольство, приношу извинения за задержку. Сейчас проверю, что с заказом. Одну секунду.",
        },
        {"speaker": "caller", "message": "Давайте. Это уже совсем никуда не годится."},
        {
            "speaker": "assistant",
            "message": "Вижу: заказ задержан на сортировке из-за повреждения упаковки. Могу оформить повторную отправку с приоритетной доставкой за наш счёт или полный возврат. Что вам удобнее?",
        },
        {
            "speaker": "caller",
            "message": "Ну, отправляйте повторно, раз так. Но мне нужны какие-то гарантии по срокам.",
        },
        {
            "speaker": "assistant",
            "message": "Оформил повторную отправку с приоритетом — доставка завтра до 18:00. Также добавил промокод на скидку к следующему заказу. Номер обращения отправлю в СМС.",
        },
        {"speaker": "caller", "message": "Хорошо, посмотрим. Если завтра не приедет — буду требовать возврат."},
        {
            "speaker": "assistant",
            "message": "Понимаю. Завтра после доставки я перезвоню убедиться, что всё в порядке. Ещё раз приношу извинения.",
        },
    ]
)

# (dialog_idx, assistant_name, direction, summary, sentiment, score, weight)
SCENARIOS = [
    (
        0,
        "Алексей из поддержки",
        CallDirectionEnum.INCOMING,
        "Уточнение статуса доставки заказа № 45821. Посылка передана в доставку, ожидаемая дата — пятница.",
        SentimentEnum.POSITIVE,
        0.62,
        4,
    ),
    (
        1,
        "Ольга из справочной",
        CallDirectionEnum.INCOMING,
        "Клиент не получил подтверждение оплаты на почту. Проверена папка «Спам», письмо найдено, вопрос закрыт.",
        SentimentEnum.NEUTRAL,
        0.15,
        2,
    ),
    (
        2,
        "Алексей из поддержки",
        CallDirectionEnum.INCOMING,
        "Клиент запросил возврат за недавний заказ. Заявка оформлена, сроки возврата на карту — до пяти рабочих дней.",
        SentimentEnum.NEUTRAL,
        -0.05,
        3,
    ),
    (
        3,
        "Мария из продаж",
        CallDirectionEnum.OUTGOING,
        "Квалификация лида завершена. ЛПР подтверждён, демо назначено на следующую среду в 11:00.",
        SentimentEnum.POSITIVE,
        0.7,
        2,
    ),
    (
        4,
        "Дмитрий из отдела продаж",
        CallDirectionEnum.OUTGOING,
        "Холодный звонок новому контакту. Интерес зафиксирован, собран email для отправки презентации.",
        SentimentEnum.NEUTRAL,
        0.2,
        2,
    ),
    (
        5,
        "Нина из отдела качества",
        CallDirectionEnum.OUTGOING,
        "NPS-опрос. Клиент поставил 9 из 10, предложил ускорить первый отклик.",
        SentimentEnum.POSITIVE,
        0.5,
        2,
    ),
    (
        6,
        "Нина из отдела качества",
        CallDirectionEnum.OUTGOING,
        "Опрос удовлетворённости после покупки. Оценка — 10 из 10, клиент готов оставить отзыв на Яндекс.Картах.",
        SentimentEnum.POSITIVE,
        0.9,
        2,
    ),
    (
        7,
        "Иван из квалификации",
        CallDirectionEnum.OUTGOING,
        "Верификация контактных данных. Обновлены email и мобильный номер в карточке клиента.",
        SentimentEnum.NEUTRAL,
        0.05,
        1,
    ),
    (
        8,
        "Пользовательский ассистент",
        CallDirectionEnum.OUTGOING,
        "Показания счётчика успешно зафиксированы. Электросчётчик: 12 345 кВт·ч, лицевой счёт 4567890.",
        SentimentEnum.NEUTRAL,
        0.1,
        1,
    ),
    (
        9,
        "Пользовательский ассистент",
        CallDirectionEnum.OUTGOING,
        "Автоматический тестовый звонок завершён успешно. Все шаги верификации пройдены, качество аудио — в норме.",
        SentimentEnum.NEUTRAL,
        0.0,
        1,
    ),
    (
        10,
        "Агент реактивации",
        CallDirectionEnum.OUTGOING,
        "Исходящий звонок по базе «спящих» клиентов. Персональный промокод отправлен в СМС, интерес подтверждён.",
        SentimentEnum.POSITIVE,
        0.55,
        2,
    ),
    (
        11,
        "Алексей из поддержки",
        CallDirectionEnum.INCOMING,
        "Жалоба на задержку заказа № 44102. Оформлена повторная отправка с приоритетом, выдан промокод, назначен контрольный звонок.",
        SentimentEnum.NEGATIVE,
        -0.45,
        2,
    ),
]
SCENARIO_CYCLE = [s for s in SCENARIOS for _ in range(s[6])]

WORDS_PER_SECOND = 2.3
TURN_GAP_SECONDS = 1.4


def _scenario_timeline(turns: list[dict]) -> tuple[list[int], int]:
    """Audio offsets per turn + total duration derived from the transcript itself."""
    offsets, t = [], 2.0  # гудок и приветствие
    for turn in turns:
        offsets.append(int(t * 1000))
        words = len(turn["message"].split())
        t += max(1.6, words / WORDS_PER_SECOND) + TURN_GAP_SECONDS
    return offsets, int(t + 1.5)


def _scenario_mood(turns: list[dict], final_score: float) -> list[dict] | None:
    caller_turns = sum(1 for t in turns if t["speaker"] == "caller")
    if caller_turns < 2:
        return None
    return [
        {"score": round(final_score * (k + 1) / caller_turns, 2), "caller_turn_index": k} for k in range(caller_turns)
    ]


_LOOPED_AUDIO_CACHE: dict[int, tuple[bytes, list, float]] = {}


def _looped_audio(duration_seconds: int) -> tuple[bytes, list, float] | None:
    """Loop the sample mp3 to the call's actual duration so player time matches call stats."""
    if not TEST_AUDIO_DATA:
        return None
    if duration_seconds in _LOOPED_AUDIO_CACHE:
        return _LOOPED_AUDIO_CACHE[duration_seconds]
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as src_f:
            src_f.write(TEST_AUDIO_DATA)
            src_f.flush()
            mp3 = subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-stream_loop",
                    "-1",
                    "-i",
                    src_f.name,
                    "-t",
                    str(duration_seconds),
                    "-c",
                    "copy",
                    "-f",
                    "mp3",
                    "pipe:1",
                ],
                capture_output=True,
                check=True,
            ).stdout
        pcm = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-f",
                "s16le",
                "-ar",
                "8000",
                "-ac",
                "1",
                "pipe:1",
            ],
            input=mp3,
            capture_output=True,
            check=True,
        ).stdout

        peaks = CallRecorder.compute_peaks(pcm, AUDIO.WAVEFORM_PEAKS)
        exact = len(pcm) / (8000 * 2)
        _LOOPED_AUDIO_CACHE[duration_seconds] = (mp3, peaks, exact)
        return _LOOPED_AUDIO_CACHE[duration_seconds]
    except Exception as e:
        print(f"  Warning: could not loop audio to {duration_seconds}s: {e}")
        return None


async def _mark_email_verified(session, user: User) -> None:
    if user.email_verified_at is not None:
        return
    user.email_verified_at = utcnow()
    await session.commit()
    print("  ✓ Verified demo email (the spend gate blocks calls, numbers and payment otherwise)")


async def ensure_demo_user(session) -> tuple[User, UUID]:
    """Get or create the demo user through the real signup service.

    Returns (user, workspace_id) — workspace_id comes from the demo user's only membership.
    """
    result = await session.execute(select(User).where(User.email == "demo@alloya.ru"))
    demo_user = result.scalar_one_or_none()

    if demo_user:
        print("\nDemo user already exists, skipping creation")
        await _mark_email_verified(session, demo_user)
        ws_result = await session.execute(
            select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == demo_user.id).limit(1)
        )
        return demo_user, ws_result.scalar_one()

    print("\nCreating demo user and workspace...")
    demo_user = await UserService(session).create_user(email="demo@alloya.ru", password="DemoPass0+")
    await _mark_email_verified(session, demo_user)
    print(f"  Created demo user: {demo_user.email}")
    return demo_user, demo_user.memberships[0].workspace_id


async def seed_assistants(session, workspace_id: str):
    """Create assistant records for the demo workspace."""
    result = await session.execute(select(Assistant).where(Assistant.workspace_id == workspace_id))
    existing_assistants = list(result.scalars().all())

    if len(existing_assistants) >= NUM_ASSISTANTS:
        print(f"\nAssistants already exist ({len(existing_assistants)}), skipping creation")
        return existing_assistants

    print(f"\nCreating assistants (target: {NUM_ASSISTANTS})...")
    new_assistants = []

    # Add predefined assistants first.
    for config in MOCK_ASSISTANTS:
        if len(existing_assistants) + len(new_assistants) >= NUM_ASSISTANTS:
            break

        assistant = Assistant(workspace_id=workspace_id, **config)
        session.add(assistant)
        new_assistants.append(assistant)
        print(f"  Created assistant: {config['name']}")

    # Fill remaining with additional role-based assistants.
    if len(existing_assistants) + len(new_assistants) < NUM_ASSISTANTS:
        additional_role_configs = [
            # (role, name, description, voice_override)
            (
                AgentRoleEnum.SUPPORT_AGENT,
                "Кирилл из поддержки",
                "Общая клиентская поддержка",
                "kirill",  # м
            ),
            (
                AgentRoleEnum.SUPPORT_AGENT,
                "Татьяна из службы заботы",
                "Первичная линия поддержки и маршрутизация обращений",
                "dasha",  # ж
            ),
            (
                AgentRoleEnum.QUALIFICATION_AGENT,
                "Светлана из квалификации",
                "Квалификация входящих лидов и скрининг заявок",
                "julia",  # ж
            ),
            (
                AgentRoleEnum.CUSTOM,
                "Кастомный ассистент под задачу",
                "Полностью настраиваемый агент под сценарий заказчика",
                "anton",  # м
            ),
            (
                AgentRoleEnum.QUALIFICATION_AGENT,
                "Лукас из квалификации",
                "Квалификация лидов и скрининг потенциальных клиентов",
                "zahar",  # м
            ),
            (
                AgentRoleEnum.SALES_AGENT,
                "Эмма из продаж",
                "Исходящие коммерческие звонки",
                "lera",
            ),  # ж
            (
                AgentRoleEnum.REACTIVATION_AGENT,
                "Агент по возврату клиентов",
                "Звонки для возврата неактивных клиентов",
                "masha",  # ж
            ),
            (
                AgentRoleEnum.CUSTOM,
                "Индивидуальный ассистент",
                "Полностью персонализируемый ассистент",
                None,
            ),
        ]

        existing_names = {a.name for a in existing_assistants + new_assistants}
        total_current = len(existing_assistants) + len(new_assistants)

        for i, (role, name, desc, voice_override) in enumerate(additional_role_configs):
            if total_current + i >= NUM_ASSISTANTS:
                break

            if name in existing_names:
                continue

            config = ROLE_CONFIGS[role]
            assistant = Assistant(
                workspace_id=workspace_id,
                name=name,
                description=desc,
                system_prompt=config.default_prompt,
                voice=voice_override or config.default_voice.value,
                amplua=default_amplua_for_voice(YandexVoiceEnum(voice_override or config.default_voice.value)),
                first_message_mode=config.default_first_message_mode.value,
                first_message=config.default_first_message,
                recording_enabled=False,
                role_type=role.value,
                enabled_builtin_tools=[t.value for t in config.default_enabled_builtin_tools],
                forward_phone_number=(
                    "+74950000000" if BuiltinToolEnum.TRANSFER in config.default_enabled_builtin_tools else None
                ),
            )
            session.add(assistant)
            new_assistants.append(assistant)
            existing_names.add(name)
            print(f"  Created assistant: {name} ({role.value})")

    await session.commit()

    return new_assistants + existing_assistants


def build_assistant_config(assistant: Assistant) -> dict:
    """Build assistant config snapshot for call records."""
    config = AssistantConfig(
        workspace_id=assistant.workspace_id,
        name=assistant.name,
        description=assistant.description,
        system_prompt=assistant.system_prompt,
        raw_system_prompt=assistant.system_prompt,
        voice=assistant.voice,
        enabled_builtin_tools=assistant.enabled_builtin_tools,
        first_message_mode=assistant.first_message_mode,
        first_message=assistant.first_message,
        recording_enabled=assistant.recording_enabled,
        recording_consent_message=assistant.recording_consent_message,
        role_type=assistant.role_type,
        transcript_email_recipients=assistant.transcript_email_recipients,
        forward_phone_number=assistant.forward_phone_number,
        self_improve_enabled=assistant.self_improve_enabled,
        enabled_integration_connection_ids=assistant.enabled_integration_connection_ids,
    )
    return config.model_dump(mode="json")


async def seed_calls(
    session,
    workspace_id: str,
    assistants: list[Assistant],
):
    """Create call records with messages and recordings."""
    result = await session.execute(select(Call).where(Call.workspace_id == workspace_id))
    existing_calls = list(result.scalars().all())

    if len(existing_calls) >= NUM_CALLS:
        print(f"\nCalls already exist ({len(existing_calls)}), skipping creation")
        return existing_calls

    print(f"\nCreating mock calls (target: {NUM_CALLS})...")
    now = datetime.now(UTC)
    calls_to_create = NUM_CALLS - len(existing_calls)

    # RU CallerIDs — demo is RU-locale.
    outgoing_numbers = [
        "+74951234567",  # Москва (495)
        "+78121234567",  # Санкт-Петербург (812)
        "+74992001020",  # Москва (499)
        "+78007005060",  # 8-800 toll-free
    ]

    # Round-robin so every assistant row has realistic stats (random.choice skews).
    assistant_pool = list(assistants) if assistants else [None]
    random.shuffle(assistant_pool)

    minute_rate = await _demo_minute_rate(session)
    assistants_by_name = {a.name: a for a in assistants}
    for i in range(calls_to_create):
        dialog_idx, assistant_name, direction, scenario_summary, scenario_sentiment, scenario_score, _w = (
            SCENARIO_CYCLE[i % len(SCENARIO_CYCLE)]
        )
        turns = MOCK_MESSAGES[dialog_idx]
        assistant = assistants_by_name.get(assistant_name) or assistant_pool[i % len(assistant_pool)]
        status = CALL_STATUSES[i % len(CALL_STATUSES)]

        # Weighted distribution: 50% last 7 days, 50% older (up to 60 days).
        days_ago = random.randint(0, 6) if random.random() < 0.5 else random.randint(7, 60)
        hours_ago = random.randint(0, 23)
        minutes_ago = random.randint(0, 59)
        call_time = now - timedelta(days=days_ago, hours=hours_ago, minutes=minutes_ago)

        offsets, duration = _scenario_timeline(turns)
        if status != CallStatusEnum.COMPLETED:
            duration = 0
        cost = _demo_billed_cost(duration, minute_rate)

        cost_details = None
        if status == CallStatusEnum.COMPLETED:
            # Latency synthesized; turn count and audio seconds come from the actual transcript.
            turn_count = sum(1 for t in turns if t["speaker"] == "assistant")
            latency_median = random.randint(260, 420)
            cost_details = {
                "usage": {
                    "input_text_token": random.randint(800, 2500),
                    "cached_input_text_token": random.randint(0, 1500),
                    "output_text_token": random.randint(20, 120),
                    "input_audio_second": round(
                        sum(len(t["message"].split()) for t in turns if t["speaker"] == "caller") / WORDS_PER_SECOND,
                        2,
                    ),
                    "output_audio_second": round(
                        sum(len(t["message"].split()) for t in turns if t["speaker"] == "assistant") / WORDS_PER_SECOND,
                        2,
                    ),
                },
                "wallclock_seconds": float(duration),
                "turn_latency": {
                    "turn_count": turn_count,
                    "inference": {
                        "median": latency_median,
                        "mean": latency_median + random.randint(20, 80),
                        "min": max(180, latency_median - random.randint(150, 250)),
                        "max": latency_median + random.randint(400, 900),
                    },
                },
            }

        messages = turns if status == CallStatusEnum.COMPLETED else []

        outgoing = random.choice(outgoing_numbers)
        called = DEMO_CALLER_NUMBERS[dialog_idx % len(DEMO_CALLER_NUMBERS)]

        # Add call_variables for ~30% of outbound calls to demo personalization feature.
        call_variables = None
        if dialog_idx in (3, 4) and random.random() < 0.5:
            sample_variables = [
                {"name": "Иван Петров", "company": "ООО «Сибирь»", "product": "Корпоративный"},
                {"name": "Анна Соколова", "company": "ИП Соколова", "product": "Профессиональный"},
                {"name": "Дмитрий Иванов", "company": "АО «Стандарт»", "product": "Бизнес"},
                {"name": "Екатерина Васильева", "company": "ООО «Маяк»", "product": "Старт"},
                {"name": "Сергей Новиков", "company": "ООО «Парус»", "product": "Корпоративный"},
                {"name": "Ольга Морозова", "company": "ООО «Форум»", "product": "Профессиональный"},
            ]
            call_variables = random.choice(sample_variables)

        has_recording = status == CallStatusEnum.COMPLETED and TEST_AUDIO_DATA

        assistant_config = build_assistant_config(assistant) if assistant else None

        started_at = None
        ended_at = None
        end_call_reason = None
        if status == CallStatusEnum.COMPLETED:
            started_at = call_time + timedelta(seconds=random.randint(1, 5))
            ended_at = started_at + timedelta(seconds=duration)
            end_call_reason = random.choice(
                [
                    EndCallReasonEnum.USER_HANGUP,
                    EndCallReasonEnum.USER_HANGUP,
                    EndCallReasonEnum.USER_HANGUP,
                    EndCallReasonEnum.ASSISTANT_HANGUP,
                    EndCallReasonEnum.ASSISTANT_REQUEST,
                ]
            )
        elif status == CallStatusEnum.ERROR:
            end_call_reason = EndCallReasonEnum.ERROR

        summary = None
        sentiment = None
        sentiment_score = None
        mood_curve = None
        if status == CallStatusEnum.COMPLETED:
            summary = scenario_summary
            sentiment = scenario_sentiment
            sentiment_score = scenario_score
            mood_curve = _scenario_mood(turns, scenario_score)

        if direction == CallDirectionEnum.OUTGOING:
            called_number = called
            outgoing_number = outgoing
        else:
            called_number = outgoing
            outgoing_number = called

        call = Call(
            workspace_id=workspace_id,
            assistant_id=assistant.id if assistant else None,
            assistant_config=assistant_config,
            direction=direction,
            outgoing_number=outgoing_number,
            called_number=called_number,
            status=status,
            call_sid=f"CA{random.randint(10000000000000000000, 99999999999999999999)}"
            if status == CallStatusEnum.COMPLETED
            else None,
            started_at=started_at,
            ended_at=ended_at,
            end_call_reason=end_call_reason,
            duration=duration,
            billed_cost=cost,
            currency=CurrencyEnum.RUB,
            cost_details=cost_details,
            call_variables=call_variables,
            summary=summary,
            sentiment=sentiment,
            sentiment_score=sentiment_score,
            mood_curve=mood_curve,
            created_at=call_time,
            updated_at=call_time,
        )
        session.add(call)
        await session.flush()

        # Create message records.
        if messages:
            for seq, msg in enumerate(messages):
                speaker = SpeakerEnum(msg.get("speaker", "system"))
                content = msg.get("message", "")
                message_record = Message(
                    call_id=call.id,
                    speaker=speaker,
                    content=content,
                    sequence=seq,
                    audio_offset_ms=offsets[seq] if seq < len(offsets) else None,
                )
                session.add(message_record)

        # Upload recording.
        if has_recording:
            looped = _looped_audio(duration)
            recording_key = recording_storage_key(call.id)
            if looped:
                mp3, peaks, exact = looped
                await save_file(recording_key, mp3, content_type="audio/mpeg")
                call.recording_peaks = peaks
                call.recording_duration = round(exact, 1)
            else:
                await save_file(recording_key, TEST_AUDIO_DATA, content_type="audio/mpeg")
                call.recording_peaks = TEST_AUDIO_PEAKS
                call.recording_duration = TEST_AUDIO_DURATION
            call.recording_key = recording_key

        if (i + 1) % 10 == 0 or i == calls_to_create - 1:
            print(f"  Created {i + 1}/{calls_to_create} calls...")

    await session.commit()
    print(f"  ✓ Total calls created: {calls_to_create}")
    if TEST_AUDIO_DATA:
        print("  🎵 All completed calls have audio recordings")

    # Refresh calls list.
    result = await session.execute(select(Call).where(Call.workspace_id == workspace_id))
    return list(result.scalars().all())


async def seed_phone_numbers(session, workspace_id: str, assistants: list[Assistant]):
    """Create default phone number record for the workspace."""
    # Check if phone number already exists.
    result = await session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == workspace_id))
    existing_phones = list(result.scalars().all())

    if existing_phones:
        print(f"\nPhone numbers already exist ({len(existing_phones)}), skipping creation")
        return existing_phones

    print("\nCreating default phone number record...")

    # Use the first assistant as the default for inbound calls.
    default_assistant = assistants[0] if assistants else None

    by_name = {a.name: a for a in assistants}
    # +79011297161 is the real МТС Exolve DID we own (mobile, carried over LiveKit; +79585559611 was
    # lost to the orphan-sweep incident 2026-07-02). The other two are illustrative demo placeholders
    # so the numbers list shows variety (city + 8-800).
    specs = [
        (
            "+79011297161",
            "Мобильный номер — Exolve",
            TelephonyProviderEnum.LIVEKIT,
            21000,
            by_name.get("Алексей из поддержки") or default_assistant,
        ),
        (
            "+78121234567",
            "Линия поддержки — Санкт-Петербург",
            TelephonyProviderEnum.LIVEKIT,
            0,
            by_name.get("Ольга из справочной") or default_assistant,
        ),
        (
            "+78007005060",
            "Горячая линия 8-800",
            TelephonyProviderEnum.LIVEKIT,
            0,
            by_name.get("Алексей из поддержки") or default_assistant,
        ),
    ]
    real_dids = {"+79011297161"}  # only numbers we actually own at Exolve carry a resource id
    phones = []
    for number, name, provider, fee, assigned in specs:
        phone = PhoneNumber(
            phone_number=number,
            friendly_name=name,
            workspace_id=workspace_id,
            assistant_id=assigned.id if assigned else None,
            provider=provider,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.ACTIVE,
            capabilities={"voice": True, "sms": False},
            monthly_fee_minor=fee,
            country_code="RU" if number.startswith("+7") else None,  # ISO code, matching _country_code_for
            sip_provider_resource_id=number.lstrip("+") if number in real_dids else None,
        )
        session.add(phone)
        phones.append(phone)
    await session.commit()

    for p in phones:
        print(f"  Created phone number: {p.phone_number} ({p.friendly_name})")

    return phones


DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

FAQ_MD = """# Частые вопросы клиентов

## Что такое аллоя?
Голосовые ИИ-ассистенты, которые отвечают на телефонные звонки бизнеса: принимают входящие,
звонят сами, говорят естественно по-русски и работают круглосуточно.

## Сколько занимает подключение?
Первый ассистент отвечает на звонки через 10–15 минут после регистрации: выберите роль,
загрузите документы и закрепите номер.

## Что случится, если ассистент не знает ответа?
Он честно скажет об этом и предложит соединить с сотрудником или запланировать обратный
звонок — выдумывать факты ему запрещено.

## Можно ли оставить свой номер?
Да: настройте переадресацию коротким кодом оператора или подключите SIP-транк напрямую.

## Где хранятся записи разговоров?
На серверах в России, в зашифрованном виде, в полном соответствии со 152-ФЗ.
"""

GREETING_SCRIPTS_TXT = """Скрипты приветствия

Входящий звонок (рабочие часы):
Здравствуйте! Это цифровой ассистент компании. Подскажите, пожалуйста, чем могу помочь?

Входящий звонок (после закрытия):
Здравствуйте! Офис уже закрыт, но я приму вашу заявку прямо сейчас — расскажите, что нужно,
и менеджер перезвонит утром.

Пропущенный звонок владельца:
Руководитель сейчас на выезде, но я всё оформлю — расскажите, что вам нужно, и вам
перезвонят в ближайшее время.

Исходящий звонок-подтверждение:
Здравствуйте! Звоню подтвердить вашу запись на завтра. Вам удобно говорить?
"""

TRANSFER_POLICY_TEXT = (
    "Регламент передачи звонка сотруднику. Ассистент переводит разговор на человека, если клиент "
    "прямо просит соединить с сотрудником, если вопрос касается претензии или возврата денег, "
    "а также при любой нестандартной ситуации, которую не покрывает база знаний. Перед переводом "
    "ассистент кратко пересказывает сотруднику суть обращения. Если никто из сотрудников не отвечает "
    "в течение 30 секунд, ассистент предлагает клиенту обратный звонок и фиксирует удобное время."
)

PRICING_ONE_PAGER_TEXT = (
    "Тарифы аллоя. Росток — 9 900 рублей в месяц: 1 000 минут включено, сверх пакета 12 рублей за минуту. "
    "Дерево — 29 900 рублей в месяц: 3 500 минут включено, сверх пакета 10 рублей за минуту. "
    "Оазис — 79 900 рублей в месяц: 10 000 минут включено, сверх пакета 8 рублей за минуту. "
    "Во все тарифы входят запись и расшифровка разговоров, аналитика, база знаний и командная "
    "маршрутизация. Оплата картой или по СБП, чек по 54-ФЗ приходит на почту."
)


def build_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>' for text in paragraphs)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def knowledge_documents() -> list[tuple[str, str, bytes]]:
    return [
        ("Прайс-лист тарифов.docx", DOCX_CONTENT_TYPE, build_docx([PRICING_ONE_PAGER_TEXT])),
        ("Частые вопросы клиентов.md", "text/markdown", FAQ_MD.encode()),
        ("Регламент передачи звонка.docx", DOCX_CONTENT_TYPE, build_docx([TRANSFER_POLICY_TEXT])),
        ("Скрипты приветствия.txt", "text/plain", GREETING_SCRIPTS_TXT.encode()),
    ]


async def seed_knowledge_documents(session, workspace_id: str) -> None:
    """Display-only workspace documents: storage + READY rows, never in the vector backend, never attached."""
    result = await session.execute(
        select(KnowledgeDocument.original_filename).where(KnowledgeDocument.workspace_id == workspace_id)
    )
    existing = set(result.scalars().all())

    created = 0
    for original_filename, content_type, data in knowledge_documents():
        if original_filename in existing:
            continue
        doc_id = uuid4()
        storage_key = f"knowledge/{workspace_id}/{doc_id}/{original_filename}"
        await save_file(storage_key, data, content_type)
        session.add(
            KnowledgeDocument(
                id=doc_id,
                filename=original_filename,
                original_filename=original_filename,
                content_type=content_type,
                file_size=len(data),
                storage_key=storage_key,
                status=KnowledgeDocumentStatusEnum.READY,
                workspace_id=workspace_id,
            )
        )
        created += 1

    if created:
        await session.commit()
        print(f"\nCreated {created} knowledge documents")
    else:
        print("\nKnowledge documents already exist, skipping creation")


async def seed_campaigns(session, workspace_id: str, assistants: list[Assistant], demo_user_id: UUID):
    """Create demo campaigns spanning RUNNING, COMPLETED, SCHEDULED, DRAFT.

    The mix is intentional — the campaigns list page reads better when
    the status badges aren't all the same color. Realistic Russian
    campaign names + descriptions so the screenshot doesn't betray
    "demo data" at first glance.
    """
    result = await session.execute(select(Campaign).where(Campaign.workspace_id == workspace_id))
    if list(result.scalars().all()):
        print("\nCampaigns already exist, skipping creation")
        return

    if not assistants:
        print("\nNo assistants — skipping campaign creation")
        return

    print("\nCreating demo campaigns...")
    attested: list[Campaign] = []
    now = datetime.now(UTC)
    russian_named = [a for a in assistants if not a.name.lower().startswith("alloya")]
    pool = russian_named or assistants
    # Campaign tuples: (name, description, status, schedule_type, started_offset_days, completed_offset_days, list_size)
    campaigns_spec = [
        (
            "Возврат клиентов после паузы",
            "Обзвон клиентов, которые не делали заказов более 60 дней.",
            CampaignStatusEnum.RUNNING,
            ScheduleTypeEnum.RECURRING,
            -2,
            None,
            87,
        ),
        (
            "Подтверждение записи на пятницу",
            "Напоминаем клиентам о предстоящей записи и проверяем актуальность.",
            CampaignStatusEnum.COMPLETED,
            ScheduleTypeEnum.IMMEDIATE,
            -7,
            -6,
            42,
        ),
        (
            "Опрос NPS — сентябрь 2026",
            "Сбор обратной связи по итогам обращения в поддержку.",
            CampaignStatusEnum.SCHEDULED,
            ScheduleTypeEnum.SCHEDULED,
            None,
            None,
            120,
        ),
        (
            "Открытие нового филиала",
            "Информируем постоянных клиентов о новом адресе.",
            CampaignStatusEnum.DRAFT,
            ScheduleTypeEnum.IMMEDIATE,
            None,
            None,
            0,
        ),
        (
            "Активация просроченных лидов",
            "Догрев заявок старше двух недель без ответа менеджера.",
            CampaignStatusEnum.COMPLETED,
            ScheduleTypeEnum.IMMEDIATE,
            -14,
            -12,
            58,
        ),
    ]

    for idx, (name, desc, status, schedule_type, started_off, completed_off, list_size) in enumerate(campaigns_spec):
        call_list = [
            {"phone": f"+79{random.randint(100_000_000, 999_999_999)}", "name": None} for _ in range(list_size)
        ]
        scheduled_at = now + timedelta(days=2) if status == CampaignStatusEnum.SCHEDULED else None
        campaign = Campaign(
            name=name,
            description=desc,
            status=status,
            schedule_type=schedule_type,
            scheduled_at=scheduled_at,
            call_list=call_list or None,
            workspace_id=workspace_id,
            assistant_id=pool[idx % len(pool)].id,
            started_at=now + timedelta(days=started_off) if started_off is not None else None,
            completed_at=now + timedelta(days=completed_off) if completed_off is not None else None,
        )
        session.add(campaign)
        if status in ATTESTED_CAMPAIGN_STATUSES:
            attested.append(campaign)
    await session.commit()
    print(f"  ✓ Created {len(campaigns_spec)} demo campaigns")

    service = CampaignService(session)
    for campaign in attested:
        await service.record_attestation(
            campaign=campaign,
            user_id=demo_user_id,
            call_purpose=CallPurposeEnum.INFORMING,
            client_ip=None,
        )
    print(f"  ✓ Recorded {len(attested)} consent attestations")


async def seed_billing_data(session, workspace_id: str) -> None:
    """Upgrade the demo trial sub to ACTIVE Tree + seed payment methods + history."""
    existing_result = await session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
    existing_sub = existing_result.scalar_one_or_none()
    if existing_sub and existing_sub.status == SubscriptionStatusEnum.ACTIVE:
        print("\n⏭️  Billing data already exists — skipping.")
        return

    tree_result = await session.execute(select(BillingPlan).where(BillingPlan.slug == "tree"))
    tree_plan = tree_result.scalar_one_or_none()
    if not tree_plan:
        print("  ⚠️  Tree plan not found — skipping billing data.")
        return

    print("\nSeeding billing data (subscription, payment methods, payments)...")

    # Route through prod path so demo sub matches customer-converted sub.
    subscription = await PaymentService(session)._activate_or_create_subscription(
        workspace_id=workspace_id,
        plan_id=tree_plan.id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    now = subscription.current_period_start

    payments = [
        # Current month — succeeded
        Payment(
            workspace_id=workspace_id,
            subscription_id=subscription.id,
            amount=tree_plan.monthly_price,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id=f"cp-txn-demo-{now.strftime('%Y%m')}",
            description=f"Tree plan — {now.strftime('%B %Y')}",
            paid_at=now - timedelta(days=2),
        ),
        # Last month — succeeded
        Payment(
            workspace_id=workspace_id,
            subscription_id=subscription.id,
            amount=tree_plan.monthly_price,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id=f"cp-txn-demo-{(now - timedelta(days=35)).strftime('%Y%m')}",
            description=f"Tree plan — {(now - timedelta(days=35)).strftime('%B %Y')}",
            paid_at=now - timedelta(days=32),
        ),
        # 3 months ago — failed (retry succeeded after)
        Payment(
            workspace_id=workspace_id,
            subscription_id=subscription.id,
            amount=tree_plan.monthly_price,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.FAILED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id=f"cp-txn-demo-fail-{(now - timedelta(days=95)).strftime('%Y%m')}",
            description=f"Tree plan — {(now - timedelta(days=95)).strftime('%B %Y')} (declined)",
        ),
        # 3 months ago — succeeded (retry)
        Payment(
            workspace_id=workspace_id,
            subscription_id=subscription.id,
            amount=tree_plan.monthly_price,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id=f"cp-txn-demo-retry-{(now - timedelta(days=95)).strftime('%Y%m')}",
            description=f"Tree plan — {(now - timedelta(days=95)).strftime('%B %Y')} (retry)",
            paid_at=now - timedelta(days=94),
        ),
    ]
    session.add_all(payments)

    await session.commit()
    print("  ✓ Created subscription (Tree plan, active)")
    print(f"  ✓ Created {len(payments)} payment history records")

    await apply_balance_delta(
        db=session,
        subscription=subscription,
        delta_minor=DEMO_WALLET_TOPUP_MINOR,
        reason=BalanceReasonEnum.TOPUP,
    )
    await session.commit()
    print(f"  ✓ Topped up the demo wallet ({DEMO_WALLET_TOPUP_MINOR // 100} ₽)")


def _pick_team_members(assistants: list[Assistant]) -> list[Assistant]:
    """Pick up to 3 distinct assistants for a demo team, preferring a support → sales → qualification roster."""
    preferred = [AgentRoleEnum.SUPPORT_AGENT, AgentRoleEnum.SALES_AGENT, AgentRoleEnum.QUALIFICATION_AGENT]
    members: list[Assistant] = []
    used: set = set()
    for role in preferred:
        match = next((a for a in assistants if a.role_type == role and a.id not in used), None)
        if match:
            members.append(match)
            used.add(match.id)
    for a in assistants:  # backfill to 3 from whatever remains
        if len(members) >= 3:
            break
        if a.id not in used:
            members.append(a)
            used.add(a.id)
    return members[:3]


async def seed_team(session, workspace_id: str, assistants: list[Assistant]) -> tuple[Team | None, list[Assistant]]:
    """Create one demo team (1:N membership via Assistant.team_id), idempotent."""
    existing = (await session.execute(select(Team).where(Team.workspace_id == workspace_id))).scalars().first()
    if existing:
        members = [a for a in assistants if a.team_id == existing.id]
        print(f"\nTeam already exists ('{existing.name}'), skipping creation")
        return existing, members

    members = _pick_team_members(assistants)
    if len(members) < 2:
        print("\nNot enough assistants to form a demo team, skipping")
        return None, []

    team = Team(
        workspace_id=workspace_id,
        name="Отдел продаж и поддержки",
        description="Демо-команда: первая линия принимает звонок и передаёт профильному специалисту.",
    )
    session.add(team)
    await session.flush()
    for index, member in enumerate(members):
        member.team_id = team.id
        member.is_team_entry = index == 0
    await session.commit()
    print(f"\nCreated team '{team.name}' with {len(members)} members (entry: {members[0].name})")
    return team, members


async def seed_extra_teams(session, workspace_id: str, assistants: list[Assistant]) -> None:
    """Two more teams from still-unassigned assistants so /teams shows real depth (matches the platform shot)."""
    teams = list((await session.execute(select(Team).where(Team.workspace_id == workspace_id))).scalars())
    if len(teams) >= 3:
        print("Extra teams already exist, skipping")
        return

    free = [a for a in assistants if a.team_id is None]
    specs = [
        ("Горячая линия 8-800", "Входящие обращения: справки по заказам, доставке и возвратам."),
        ("Возврат и удержание", "Реактивация «спящих» клиентов и контроль качества после обращений."),
    ]
    for name, description in specs:
        if len(free) < 2:
            break
        members, free = free[:2], free[2:]
        team = Team(workspace_id=workspace_id, name=name, description=description)
        session.add(team)
        await session.flush()
        for index, member in enumerate(members):
            member.team_id = team.id
            member.is_team_entry = index == 0
        print(f"  Created team '{name}' with {len(members)} members")
    await session.commit()


async def seed_team_call(session, workspace_id: str, team: Team | None, members: list[Assistant]) -> None:
    """Create one completed team-handoff call so the call-detail config timeline is demoable, idempotent."""
    if team is None or len(members) < 2:
        return
    if (await session.execute(select(Call).where(Call.team_id == team.id))).scalars().first():
        print("Team handoff call already exists, skipping")
        return

    # members is an unordered filter when an existing team is reused — anchor `entry` to the real entry.
    entry = next((m for m in members if m.is_team_entry), members[0])
    specialist = next((m for m in members if m.id != entry.id), members[1])
    minute_rate = await _demo_minute_rate(session)
    now = datetime.now(UTC)
    call_time = now - timedelta(days=1, hours=2)
    started_at = call_time + timedelta(seconds=2)
    handoff_at = started_at + timedelta(seconds=38)
    duration = 132
    entry_config = build_assistant_config(entry)
    specialist_config = build_assistant_config(specialist)

    call = Call(
        workspace_id=workspace_id,
        assistant_id=entry.id,
        team_id=team.id,
        assistant_config=entry_config,
        assistant_config_history=[
            {"assistant_id": str(entry.id), "name": entry.name, "config": entry_config, "at": started_at.isoformat()},
            {
                "assistant_id": str(specialist.id),
                "name": specialist.name,
                "config": specialist_config,
                "at": handoff_at.isoformat(),
            },
        ],
        direction=CallDirectionEnum.INCOMING,
        outgoing_number="+74951234567",
        called_number="+79991234567",
        status=CallStatusEnum.COMPLETED,
        call_sid=f"CA{random.randint(10000000000000000000, 99999999999999999999)}",
        started_at=started_at,
        ended_at=started_at + timedelta(seconds=duration),
        end_call_reason=EndCallReasonEnum.USER_HANGUP,
        duration=duration,
        billed_cost=_demo_billed_cost(duration, minute_rate),
        currency=CurrencyEnum.RUB,
        summary="Клиент обратился на первую линию и был передан профильному специалисту, вопрос решён.",
        sentiment=SentimentEnum.POSITIVE,
        sentiment_score=0.6,
        created_at=call_time,
        updated_at=call_time,
    )
    session.add(call)
    await session.flush()

    transcript = [
        ("caller", "Здравствуйте! Хочу уточнить по тарифам и оформить заявку."),
        ("assistant", f"Здравствуйте! Это {entry.name}. Секунду, подключу профильного специалиста."),
        ("system", f"Передано специалисту: {specialist.name}"),
        ("assistant", "На связи. Подскажу по тарифам — какой объём вас интересует?"),
        ("caller", "Около десяти лицензий на год."),
        ("assistant", "Отлично, подготовлю предложение и пришлю детали. Спасибо за обращение!"),
    ]
    for seq, (speaker, content) in enumerate(transcript):
        session.add(Message(call_id=call.id, speaker=SpeakerEnum(speaker), content=content, sequence=seq))
    await session.commit()
    print(f"  Created team-handoff call ({entry.name} → {specialist.name}) with config timeline")


async def seed_database() -> None:
    """Main seeding orchestration function."""
    try:
        await init_storage()

        async with async_session_maker() as session:
            # Step 1: Ensure demo user exists.
            demo_user, workspace_id = await ensure_demo_user(session)

            # Step 2: Create assistants.
            assistants = await seed_assistants(session, workspace_id)

            # Step 3: Create phone numbers.
            await seed_phone_numbers(session, workspace_id, assistants)

            # Step 3.5: Workspace knowledge documents (display-only, never attached).
            await seed_knowledge_documents(session, workspace_id)

            # Step 4: Create calls with messages and recordings.
            await seed_calls(session, workspace_id, assistants)

            # Step 4.5: A demo team + one team-handoff call (showcases the call-detail config timeline).
            team, team_members = await seed_team(session, workspace_id, assistants)
            await seed_team_call(session, workspace_id, team, team_members)
            await seed_extra_teams(session, workspace_id, assistants)

            # Step 5: campaigns (cosmetic metadata only).
            await seed_campaigns(session, workspace_id, assistants, demo_user.id)

            # Step 6: Billing data.
            await seed_billing_data(session, workspace_id)

            print("\n✅ Seed data complete!")
            print("\nDemo credentials:")
            print("  Email: demo@alloya.ru")
            print("  Password: DemoPass0+")
    finally:
        await close_storage()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_database())
