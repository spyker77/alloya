import asyncio
import random
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum, BuiltinToolEnum, YandexVoiceEnum, default_amplua_for_voice
from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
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
from src.infrastructure.db import async_session_maker, engine
from src.infrastructure.storage import init_storage, save_file
from src.integrations.crypto import get_default_crypto
from src.models.assistant import Assistant
from src.models.billing import BillingPlan, Payment, PaymentMethod, Subscription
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
from src.services.billing import calculate_billable_cost

NUM_CALLS = 55  # creates ~3 pages at 20 per page
NUM_ASSISTANTS = 20  # 10 predefined + 10 additional (balanced across EN/RU)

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

            from src.handlers.call_helpers.audio import CallRecorder
            from src.handlers.call_helpers.constants import AUDIO

            TEST_AUDIO_PEAKS = CallRecorder.compute_peaks(pcm_data, AUDIO.WAVEFORM_PEAKS)
            print(f"  Computed {len(TEST_AUDIO_PEAKS)} peaks, duration: {TEST_AUDIO_DURATION:.1f}s")
        except Exception as e:
            print(f"  Warning: Could not compute peaks from test audio: {e}")

# Итоговые сводки завершённых звонков — по типам ролей ассистентов.
# Используются в UI и на лендинге как примеры реальных разговоров.
SAMPLE_SUMMARIES = [
    # Поддержка (входящие обращения клиентов)
    "Клиент уточнял наличие товара на складе. Получил информацию об остатках, вопрос решён в рамках одного звонка.",
    "Техническая поддержка по проблеме входа в личный кабинет. Клиент проведён по шагам сброса пароля, доступ восстановлен.",
    "Клиент запросил возврат за недавний заказ. Заявка оформлена, сроки возврата на карту — до пяти рабочих дней.",
    "Запрос по тарифам и опциям. Клиент получил развёрнутую консультацию и выбрал переход на тариф «Дерево».",
    "Повторное обращение по ранее открытому тикету. Подтверждено, что проблема устранена, клиент доволен.",
    "Уточнение статуса доставки заказа № 45821. Посылка в сортировочном центре, ожидаемая дата — послезавтра.",
    "Клиент не получил подтверждение оплаты на почту. Проверена папка «Спам», письмо найдено, вопрос закрыт.",
    "Обращение по отслеживанию посылки СДЭК. Трек-номер отправлен в СМС, срок доставки — 2–3 дня.",
    "Вопрос по условиям гарантии на электротехнику. Клиенту отправлены ссылки на регламент и форму заявки.",
    # Продажи (исходящие квалификационные звонки)
    "Исходящий звонок по тёплому лиду. Клиент заинтересован в тарифе «Океан», согласовал получение кейсов по email.",
    "Квалификация лида завершена. ЛПР подтверждён, демо назначено на следующую среду в 11:00.",
    "Последующий звонок по сделке. Клиент попросил перезвонить после согласования бюджета — контакт через четверг.",
    "Холодный звонок новому контакту. Интерес зафиксирован, собран email для отправки презентации.",
    "Звонок по запросу с сайта. Потенциальный клиент согласен на демо — слот во вторник 14:00 забронирован.",
    "Исходящий звонок по базе «спящих» клиентов. Запрос обновления КП, отправлено в течение часа.",
    "Квалификация заявки на платформу. Выяснен объём звонков (около 400 в день), назначен разговор с руководителем.",
    # Оценка удовлетворённости (опросы NPS и обратной связи)
    "Опрос удовлетворённости после обращения в поддержку. Оценка — 9 из 10, положительный отзыв о скорости ответа.",
    "NPS-опрос. Клиент поставил 8 из 10, предложил ускорить первичный отклик в чате.",
    "Контрольный звонок по качеству. Клиент подтвердил, что вопрос полностью решён, благодарит оператора.",
    "Сбор обратной связи по новому кабинету. Клиент отметил удобство, но попросил добавить экспорт отчётов в Excel.",
    "Опрос удовлетворённости после покупки. Оценка — 10 из 10, клиент готов оставить отзыв на Яндекс.Картах.",
    "NPS-опрос «детрактора». Клиент указал на долгое рассмотрение рекламации — тикет эскалирован руководителю.",
    # Сбор данных (верификация и счётчики)
    "Показания счётчика успешно зафиксированы. Электросчётчик: 12 345 кВт·ч, лицевой счёт 4567890.",
    "Сбор данных завершён. Показания счётчика воды — 8 234 м³, записаны и подтверждены клиентом.",
    "Верификация контактных данных. Обновлены email и мобильный номер в карточке клиента.",
    "Звонок по сбору данных. Уточнён и зафиксирован фактический адрес доставки счетов.",
    "Актуализация контактных предпочтений. Клиент согласился на рассылку по email, СМС отключены.",
    "Подтверждение персональных данных по 152-ФЗ. Клиент идентифицирован, согласие на обработку получено.",
    # QA-агент (автоматические системные проверки)
    "Автоматический тестовый звонок завершён успешно. Все шаги верификации пройдены, качество аудио — в норме.",
    "Системный тест. Распознавание речи подтверждено, задержка ответа — в пределах допустимого.",
    "QA-прогон завершён. Критерии пройдены, ошибок в маршрутизации и вызове инструментов не обнаружено.",
]


def _build_role_based_assistant(
    role: AgentRoleEnum,
    name: str,
    description: str | None = None,
    language: LanguageEnum = LanguageEnum.RU,
    llm_model: str = DEFAULT_REALTIME_MODEL,
    voice: str | None = None,
) -> dict:
    """Build an assistant config from a role, using role defaults."""
    config = ROLE_CONFIGS[role]
    return {
        "name": name,
        "description": description or config.description,
        "system_prompt": config.default_prompt,
        "llm_model": llm_model,
        "voice": voice or config.default_voice.value,
        "amplua": default_amplua_for_voice(YandexVoiceEnum(voice or config.default_voice.value)),
        "language": language,
        "vad_mode": config.default_vad_mode,
        "silence_timeout_seconds": config.default_silence_timeout_seconds,
        "max_duration_seconds": config.default_max_duration_seconds,
        "first_message_mode": config.default_first_message_mode.value,
        "first_message": config.default_first_message,
        "recording_enabled": False,
        "role_type": role.value,
        "enabled_builtin_tools": [t.value for t in config.default_enabled_builtin_tools],
        "forward_phone_number": (
            "+74950000000" if BuiltinToolEnum.TRANSFER in config.default_enabled_builtin_tools else None
        ),
    }


# Образцовые ассистенты — по одному-два на каждую роль.
# Используют встроенную систему ролей с оптимизированными настройками.
MOCK_ASSISTANTS = [
    # Поддержка — входящие обращения
    _build_role_based_assistant(
        role=AgentRoleEnum.SUPPORT_AGENT,
        name="Алексей из поддержки",
        description="Входящие обращения клиентов и поддержка",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="zahar",  # м
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SUPPORT_AGENT,
        name="Ольга из справочной",
        description="Консультации по тарифам, доставке и возвратам",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="alena",  # ж
    ),
    # Продажи — исходящие звонки
    _build_role_based_assistant(
        role=AgentRoleEnum.SALES_AGENT,
        name="Мария из продаж",
        description="Исходящие звонки по продажам",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="marina",  # ж
    ),
    _build_role_based_assistant(
        role=AgentRoleEnum.SALES_AGENT,
        name="Дмитрий из отдела продаж",
        description="Холодные звонки и отработка заявок с сайта",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="zahar",  # м
    ),
    # Удовлетворённость — опросы NPS и обратной связи
    _build_role_based_assistant(
        role=AgentRoleEnum.SATISFACTION_AGENT,
        name="Нина из отдела качества",
        description="Опросы удовлетворённости, сбор NPS и обратной связи",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="jane",  # ж
    ),
    # Квалификация лидов
    _build_role_based_assistant(
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        name="Иван из квалификации",
        description="Квалификация входящих лидов и сбор ключевой информации",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="ermil",  # м
    ),
    # Реактивация — возврат «спящих» клиентов
    _build_role_based_assistant(
        role=AgentRoleEnum.REACTIVATION_AGENT,
        name="Агент реактивации",
        description="Возврат неактивных клиентов и актуализация контактов",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="omazh",  # ж
    ),
    # Произвольный ассистент — кастомный промпт
    _build_role_based_assistant(
        role=AgentRoleEnum.CUSTOM,
        name="Пользовательский ассистент",
        description="Полностью настраиваемый агент под сценарий заказчика",
        language=LanguageEnum.RU,
        llm_model=DEFAULT_REALTIME_MODEL,
        voice="alexander",  # м
    ),
]

# Образцовые диалоги — на русском, реалистичные сценарии по ролям.
# Используются как примеры расшифровок в UI и на лендинге.
MOCK_MESSAGES = [
    # Поддержка — входящие обращения (первым говорит клиент)
    # Алексей из поддержки — статус заказа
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
    # Ольга из справочной — вопрос по счёту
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
    # Алексей из поддержки — возврат и трек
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
    # Продажи — исходящие звонки (первым говорит ассистент)
    # Мария из продаж — квалификация лида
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
    # Дмитрий из продаж — холодный звонок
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
    # Удовлетворённость — исходящие опросы
    # Нина из отдела качества — NPS-опрос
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
    # Нина из отдела качества — сбор отзывов после покупки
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
    # Сбор данных — верификация и счётчики
    # Агент сбора данных — верификация контактов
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
    # Агент сбора данных — показания электросчётчика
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
    # QA-агент — автоматические проверки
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

# Enums for random data generation.
CALL_STATUSES = [
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.COMPLETED,
    CallStatusEnum.ERROR,
    CallStatusEnum.ERROR,
]

CALL_DIRECTIONS = [
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.OUTGOING,
    CallDirectionEnum.INCOMING,
]


async def ensure_demo_user(session) -> tuple[User, UUID]:
    """Get or create the demo user through the real signup service.

    Returns (user, workspace_id) — workspace_id comes from the demo user's only membership.
    """
    from src.services.user import UserService

    result = await session.execute(select(User).where(User.email == "demo@alloya.ru"))
    demo_user = result.scalar_one_or_none()

    if demo_user:
        print("\nDemo user already exists, skipping creation")
        ws_result = await session.execute(
            select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == demo_user.id).limit(1)
        )
        return demo_user, ws_result.scalar_one()

    print("\nCreating demo user and workspace...")
    demo_user = await UserService(session).create_user(email="demo@alloya.ru", password="DemoPass0+")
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
        # Дополнительные ассистенты по ролям — все на русском.
        additional_role_configs = [
            # (role, name, description, language, voice_override)
            (
                AgentRoleEnum.SUPPORT_AGENT,
                "Кирилл из поддержки",
                "Общая клиентская поддержка",
                LanguageEnum.RU,
                "kirill",  # м
            ),
            (
                AgentRoleEnum.SUPPORT_AGENT,
                "Татьяна из службы заботы",
                "Первичная линия поддержки и маршрутизация обращений",
                LanguageEnum.RU,
                "dasha",  # ж
            ),
            (
                AgentRoleEnum.QUALIFICATION_AGENT,
                "Светлана из квалификации",
                "Квалификация входящих лидов и скрининг заявок",
                LanguageEnum.RU,
                "julia",  # ж
            ),
            (
                AgentRoleEnum.CUSTOM,
                "Кастомный ассистент под задачу",
                "Полностью настраиваемый агент под сценарий заказчика",
                LanguageEnum.RU,
                "anton",  # м
            ),
            (
                AgentRoleEnum.QUALIFICATION_AGENT,
                "Лукас из квалификации",
                "Квалификация лидов и скрининг потенциальных клиентов",
                LanguageEnum.RU,
                "zahar",  # м
            ),
            (
                AgentRoleEnum.SALES_AGENT,
                "Эмма из продаж",
                "Исходящие коммерческие звонки",
                LanguageEnum.RU,
                "lera",
            ),  # ж
            (
                AgentRoleEnum.REACTIVATION_AGENT,
                "Агент по возврату клиентов",
                "Звонки для возврата неактивных клиентов",
                LanguageEnum.RU,
                "masha",  # ж
            ),
            (
                AgentRoleEnum.CUSTOM,
                "Индивидуальный ассистент",
                "Полностью персонализируемый ассистент",
                LanguageEnum.RU,
                None,
            ),
        ]

        existing_names = {a.name for a in existing_assistants + new_assistants}
        total_current = len(existing_assistants) + len(new_assistants)
        models = [DEFAULT_REALTIME_MODEL]

        for i, (role, name, desc, lang, voice_override) in enumerate(additional_role_configs):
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
                llm_model=random.choice(models),
                voice=voice_override or config.default_voice.value,
                amplua=default_amplua_for_voice(YandexVoiceEnum(voice_override or config.default_voice.value)),
                language=lang,
                vad_mode=config.default_vad_mode,
                silence_timeout_seconds=config.default_silence_timeout_seconds,
                max_duration_seconds=config.default_max_duration_seconds,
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
        language=assistant.language,
        voice=assistant.voice,
        llm_model=assistant.llm_model,
        vad_mode=assistant.vad_mode,
        silence_timeout_seconds=assistant.silence_timeout_seconds,
        max_duration_seconds=assistant.max_duration_seconds,
        enabled_builtin_tools=assistant.enabled_builtin_tools,
        first_message_mode=assistant.first_message_mode,
        first_message=assistant.first_message,
        tools=assistant.tools,
        recording_enabled=assistant.recording_enabled,
        recording_consent_message=assistant.recording_consent_message,
        role_type=assistant.role_type,
        transcript_email_recipients=assistant.transcript_email_recipients,
        forward_phone_number=assistant.forward_phone_number,
        auto_retry_enabled=assistant.auto_retry_enabled,
        auto_retry_max_attempts=assistant.auto_retry_max_attempts,
        auto_retry_delay_minutes=assistant.auto_retry_delay_minutes,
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

    for i in range(calls_to_create):
        assistant = assistant_pool[i % len(assistant_pool)]
        status = random.choice(CALL_STATUSES)
        direction = random.choice(CALL_DIRECTIONS)

        # Weighted distribution: 50% last 7 days, 50% older (up to 60 days).
        days_ago = random.randint(0, 6) if random.random() < 0.5 else random.randint(7, 60)
        hours_ago = random.randint(0, 23)
        minutes_ago = random.randint(0, 59)
        call_time = now - timedelta(days=days_ago, hours=hours_ago, minutes=minutes_ago)

        duration = random.randint(15, 600) if status == CallStatusEnum.COMPLETED else 0
        cost = calculate_billable_cost(duration, CurrencyEnum.RUB) if duration else 0

        cost_details = None
        if status == CallStatusEnum.COMPLETED:
            # Synthesize realistic latency + usage facts so the detail page widgets render.
            turn_count = max(2, duration // random.randint(8, 14))
            latency_median = random.randint(420, 720)
            cost_details = {
                "usage": {
                    "input_text_token": random.randint(800, 2500),
                    "cached_input_text_token": random.randint(0, 1500),
                    "output_text_token": random.randint(20, 120),
                    "input_audio_second": round(duration * random.uniform(0.3, 0.5), 2),
                    "output_audio_second": round(duration * random.uniform(0.3, 0.5), 2),
                },
                "wallclock_seconds": float(duration),
                "turn_latency": {
                    "turn_count": turn_count,
                    "pipeline": {
                        "median": latency_median,
                        "mean": latency_median + random.randint(20, 80),
                        "min": max(180, latency_median - random.randint(150, 250)),
                        "max": latency_median + random.randint(400, 900),
                    },
                },
            }

        messages = random.choice(MOCK_MESSAGES) if status == CallStatusEnum.COMPLETED else []

        outgoing = random.choice(outgoing_numbers)
        called = f"+79{random.randint(100_000_000, 999_999_999)}"

        # Add call_variables for ~30% of outbound calls to demo personalization feature.
        call_variables = None
        if direction == CallDirectionEnum.OUTGOING and random.random() < 0.3:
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
                    EndCallReasonEnum.SILENCE_TIMEOUT,
                    EndCallReasonEnum.MAX_DURATION_REACHED,
                ]
            )
        elif status == CallStatusEnum.ERROR:
            end_call_reason = EndCallReasonEnum.ERROR

        summary = None
        sentiment = None
        sentiment_score = None
        if status == CallStatusEnum.COMPLETED:
            summary = random.choice(SAMPLE_SUMMARIES)
            sentiment = random.choices(
                [SentimentEnum.POSITIVE, SentimentEnum.NEUTRAL, SentimentEnum.NEGATIVE],
                weights=[60, 25, 15],
            )[0]
            if sentiment == SentimentEnum.POSITIVE:
                sentiment_score = round(random.uniform(0.3, 1.0), 2)
            elif sentiment == SentimentEnum.NEGATIVE:
                sentiment_score = round(random.uniform(-1.0, -0.3), 2)
            else:
                sentiment_score = round(random.uniform(-0.3, 0.3), 2)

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
                )
                session.add(message_record)

        # Upload recording.
        if has_recording:
            recording_key = f"{call.id}.mp3"
            await save_file(recording_key, TEST_AUDIO_DATA, content_type="audio/mpeg")
            call.recording_key = recording_key
            call.recording_peaks = TEST_AUDIO_PEAKS
            call.recording_duration = TEST_AUDIO_DURATION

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

    # Prefer env-configured Twilio test DID; otherwise use a RU placeholder.
    if CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER:
        phone_number_value = CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER
        provider = TelephonyProviderEnum.TWILIO
        friendly_name = "Primary Twilio Number"
    else:
        phone_number_value = "+74951234567"
        provider = TelephonyProviderEnum.VOXIMPLANT
        friendly_name = "Демо-номер"

    phone = PhoneNumber(
        phone_number=phone_number_value,
        friendly_name=friendly_name,
        workspace_id=workspace_id,
        assistant_id=default_assistant.id if default_assistant else None,
        provider=provider,
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        capabilities={"voice": True, "sms": False},
        country_code=phone_number_value[:3] if phone_number_value.startswith("+") else None,
    )
    session.add(phone)
    await session.commit()

    print(f"  Created phone number: {phone.phone_number}")
    if default_assistant:
        print(f"  Default assistant for inbound calls: {default_assistant.name}")

    return [phone]


async def seed_knowledge_documents(session, workspace_id: str, assistants: list[Assistant]):
    # Metadata-only rows (no files in S3 or VS) — enough for the KB tab to render.
    result = await session.execute(select(KnowledgeDocument).where(KnowledgeDocument.workspace_id == workspace_id))
    if list(result.scalars().all()):
        print("\nKnowledge documents already exist, skipping creation")
        return

    print("\nCreating demo knowledge documents...")
    docs = [
        ("Меню — Золотой олень.pdf", "application/pdf", 412_788),
        (
            "Политика возвратов.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            84_211,
        ),
        ("Частые вопросы клиентов.md", "text/markdown", 18_734),
        ("Регламент бронирования столиков.txt", "text/plain", 9_452),
    ]
    for filename, content_type, size in docs:
        doc = KnowledgeDocument(
            filename=filename,
            original_filename=filename,
            content_type=content_type,
            file_size=size,
            storage_key=f"knowledge/{workspace_id}/{filename}",
            status=KnowledgeDocumentStatusEnum.READY,
            workspace_id=workspace_id,
        )
        # Link each doc to the first assistant so the assistant detail page
        # also shows knowledge attachments without further setup.
        if assistants:
            doc.assistants = [assistants[0]]
        session.add(doc)
    await session.commit()
    print(f"  ✓ Created {len(docs)} demo knowledge documents")


async def seed_campaigns(session, workspace_id: str, assistants: list[Assistant]):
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
            "Опрос NPS — апрель 2026",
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
    await session.commit()
    print(f"  ✓ Created {len(campaigns_spec)} demo campaigns")


async def seed_billing_data(session, workspace_id: str) -> None:
    """Upgrade the demo trial sub to ACTIVE Tree + seed payment methods + history."""
    from src.services.payment import PaymentService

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

    crypto = get_default_crypto()
    visa_ct, visa_ver = crypto.encrypt_string("tok_visa_demo_4242")
    mc_ct, mc_ver = crypto.encrypt_string("tok_mc_demo_8888")
    visa_card = PaymentMethod(
        workspace_id=workspace_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        provider_token_encrypted=visa_ct,
        encryption_key_version=visa_ver,
        card_last_four="4242",
        card_brand="Visa",
        card_expiry_month=12,
        card_expiry_year=2027,
        is_default=True,
    )
    mc_card = PaymentMethod(
        workspace_id=workspace_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        provider_token_encrypted=mc_ct,
        encryption_key_version=mc_ver,
        card_last_four="8888",
        card_brand="Mastercard",
        card_expiry_month=6,
        card_expiry_year=2026,
        is_default=False,
    )
    session.add_all([visa_card, mc_card])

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
    print(f"  ✓ Created {len([visa_card, mc_card])} payment methods (Visa •4242, MC •8888)")
    print(f"  ✓ Created {len(payments)} payment history records")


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
        entry_assistant_id=members[0].id,
    )
    session.add(team)
    await session.flush()
    for member in members:
        member.team_id = team.id
    await session.commit()
    print(f"\nCreated team '{team.name}' with {len(members)} members (entry: {members[0].name})")
    return team, members


async def seed_team_call(session, workspace_id: str, team: Team | None, members: list[Assistant]) -> None:
    """Create one completed team-handoff call so the call-detail config timeline is demoable, idempotent."""
    if team is None or len(members) < 2:
        return
    if (await session.execute(select(Call).where(Call.team_id == team.id))).scalars().first():
        print("Team handoff call already exists, skipping")
        return

    # members is an unordered filter when an existing team is reused — anchor `entry` to the real entry.
    entry = next((m for m in members if m.id == team.entry_assistant_id), members[0])
    specialist = next((m for m in members if m.id != entry.id), members[1])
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
        billed_cost=calculate_billable_cost(duration, CurrencyEnum.RUB),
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
            _demo_user, workspace_id = await ensure_demo_user(session)

            # Step 2: Create assistants.
            assistants = await seed_assistants(session, workspace_id)

            # Step 3: Create phone numbers.
            await seed_phone_numbers(session, workspace_id, assistants)

            # Step 4: Create calls with messages and recordings.
            await seed_calls(session, workspace_id, assistants)

            # Step 4.5: A demo team + one team-handoff call (showcases the call-detail config timeline).
            team, team_members = await seed_team(session, workspace_id, assistants)
            await seed_team_call(session, workspace_id, team, team_members)

            # Step 5: KB docs + campaigns (cosmetic metadata only).
            await seed_knowledge_documents(session, workspace_id, assistants)
            await seed_campaigns(session, workspace_id, assistants)

            # Step 6: Billing data (BillingPlan catalog itself comes from alembic).
            await seed_billing_data(session, workspace_id)

            print("\n✅ Seed data complete!")
            print("\nDemo credentials:")
            print("  Email: demo@alloya.ru")
            print("  Password: DemoPass0+")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_database())
