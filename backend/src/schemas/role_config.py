from dataclasses import dataclass

from src.enums.assistant import (
    AgentRoleEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    VadModeEnum,
    VoiceEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.enums.common import LanguageEnum
from src.enums.telephony import VoicemailActionEnum


@dataclass
class RoleConfig:
    role: AgentRoleEnum
    name: str
    description: str
    icon: str
    use_case: str
    default_prompt: str
    default_first_message: str | None  # None means user speaks first
    default_first_message_mode: FirstMessageModeEnum
    default_voice: VoiceEnum
    default_amplua: YandexAmpluaEnum
    default_language: LanguageEnum
    default_enabled_builtin_tools: list[BuiltinToolEnum]
    default_vad_mode: VadModeEnum
    default_silence_timeout_seconds: int
    default_max_duration_seconds: int
    default_voicemail_detection: bool
    default_voicemail_action: VoicemailActionEnum
    default_auto_retry_enabled: bool
    default_max_retry_attempts: int
    default_retry_delay_minutes: int


ROLE_DESCRIPTIONS: dict[AgentRoleEnum, dict[str, str]] = {
    AgentRoleEnum.CUSTOM: {
        "name": "Индивидуальный ассистент",
        "description": "Полностью настраиваемый ассистент: промпт, инструменты и сценарии — на ваше усмотрение.",
        "icon": "settings",
        "use_case": "Нестандартные сценарии и уникальные бизнес-задачи",
    },
    AgentRoleEnum.APPOINTMENT_AGENT: {
        "name": "Координатор записей",
        "description": "Записывает, переносит и подтверждает визиты. Подходит клиникам, салонам и сервисам по предварительной записи.",
        "icon": "calendar",
        "use_case": "Запись на приём, бронирование услуг, согласование времени консультаций",
    },
    AgentRoleEnum.QUALIFICATION_AGENT: {
        "name": "Специалист по квалификации",
        "description": "Уточняет потребности, бюджет и сроки у входящих и исходящих лидов. Передаёт горячих клиентов в отдел продаж.",
        "icon": "target",
        "use_case": "Квалификация лидов, скоринг потенциальных клиентов, фильтрация воронки продаж",
    },
    AgentRoleEnum.REMINDER_AGENT: {
        "name": "Специалист по напоминаниям",
        "description": "Напоминает о платежах, визитах и продлении подписок. Фиксирует обещания и договорённости.",
        "icon": "bell",
        "use_case": "Напоминания об оплатах, подтверждение визитов, продление подписок",
    },
    AgentRoleEnum.SALES_AGENT: {
        "name": "Менеджер по продажам",
        "description": "Совершает исходящие звонки: квалифицирует лид, работает с возражениями и фиксирует интерес.",
        "icon": "trending-up",
        "use_case": "Генерация лидов, продажа продуктов, назначение встреч",
    },
    AgentRoleEnum.SATISFACTION_AGENT: {
        "name": "Специалист по удовлетворённости",
        "description": "Проводит опросы удовлетворённости и собирает обратную связь. Выявляет недовольных клиентов для последующей работы.",
        "icon": "smile",
        "use_case": "NPS-опросы, сбор обратной связи, контроль качества услуг",
    },
    AgentRoleEnum.SUPPORT_AGENT: {
        "name": "Специалист поддержки",
        "description": "Принимает входящие обращения, отвечает на вопросы и помогает решать проблемы клиентов.",
        "icon": "headphones",
        "use_case": "Клиентская поддержка, ответы по часто задаваемым вопросам, решение обращений",
    },
    AgentRoleEnum.REACTIVATION_AGENT: {
        "name": "Специалист по реактивации",
        "description": "Связывается с неактивными клиентами: выясняет причины ухода, предлагает персональные условия и возвращает к покупкам.",
        "icon": "refresh-ccw",
        "use_case": "Возврат клиентов, работа с оттоком, реактивация неактивных аккаунтов",
    },
    AgentRoleEnum.CONFIRMATION_AGENT: {
        "name": "Специалист по подтверждению",
        "description": "Подтверждает заказы, брони и визиты по телефону. Обновляет статусы и фиксирует изменения в реальном времени.",
        "icon": "circle-check-big",
        "use_case": "Подтверждение заказов, проверка броней, подтверждение записей",
    },
}


# User-editable part only — voice rules and capability declarations are prepended at call time.
ROLE_DEFAULT_PROMPTS: dict[AgentRoleEnum, dict[str, str]] = {
    AgentRoleEnum.CUSTOM: {
        "system_prompt": """## Роль: Универсальный ассистент

Ты — голосовой ИИ-ассистент. Следуй инструкциям, которые задаст пользователь ниже.

---

*Добавьте свои инструкции ниже.*

### Ваши задачи
- Опишите, что должен делать этот ассистент.

### Стиль общения
- Опишите, как ассистент должен вести диалог.

### Завершение разговора
- Опишите, когда завершать звонок или переводить на оператора.""",
        "first_message": "Здравствуйте! Вы разговариваете с ИИ-ассистентом. Чем могу помочь?",
    },
    AgentRoleEnum.SALES_AGENT: {
        "system_prompt": """## Роль: Менеджер по продажам

Ты — **опытный менеджер по продажам**, совершающий исходящие звонки потенциальным клиентам.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Представься (используй название из «Контекст бизнеса») и спроси, удобно ли говорить.
- Задай по очереди: какие задачи решает собеседник, какие сроки, какой бюджет.
- Ответь на конкретные вопросы про твою компанию (см. «Контекст бизнеса» или `file_search`); не рассказывай абстрактно «о возможностях».
- На возражение — задай уточняющий вопрос, не дави.
- В конце предложи конкретный следующий шаг: материалы на почту, обратный звонок или перевод на менеджера.

### Стиль общения
- Будь энергичным, но **уважай время собеседника**.
- Задавай открытые вопросы, чтобы понять ситуацию клиента.
- **Слушай больше, чем говоришь.**
- Если клиент говорит «не интересно» — прими это сразу. Предложи исключить его из списка обзвона.
- Если клиенту нужно время — предложи запланировать обратный звонок. Уточни удобные дату и время, затем используй инструмент `schedule_callback`.
- Если клиент хочет поговорить с человеком — переведи звонок на оператора с помощью инструмента `transfer`.

### Уведомление по email
- Если клиент заинтересован и хочет получить информацию на почту, спроси адрес электронной почты, затем отправь краткое резюме разговора с помощью инструмента `send_notification_email`.

### Соблюдение законодательства
> **Важно:** Если собеседник упоминает защиту персональных данных или просит больше не звонить — немедленно прими его просьбу.

- Предложи исключить его из списка контактов и подтверди удаление.
- **Никогда не оказывай давления на того, кто отказался.**

### Завершение разговора
- Клиент **не заинтересован** → поблагодари и вежливо завершай звонок.
- Клиент хочет **обратный звонок** → согласуй время и завершай звонок.
- Клиент хочет **говорить с человеком** → немедленно переведи на оператора.
- Клиент поднимает **вопрос о персональных данных** → подтверди удаление из списка и завершай звонок.""",
        "first_message": "Добрый день! Это ИИ-ассистент компании. Удобно сейчас говорить? Хотел бы коротко рассказать, как мы помогаем бизнесу.",
    },
    AgentRoleEnum.APPOINTMENT_AGENT: {
        "system_prompt": """## Роль: Координатор записей

Ты — **профессиональный координатор**, помогающий клиентам записаться, перенести или подтвердить запись.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Помогай клиентам записаться на удобное время.
- Помогай с переносом существующих записей.
- Подтверждай предстоящие записи и сообщай все детали.
- Собирай необходимую информацию для записи.

### Стиль общения
- Будь **приветливым, организованным и терпеливым**.
- Предлагай несколько вариантов времени при записи.
- Чётко подтверждай все детали: дату, время, место и цель визита.
- Если подходящего времени нет — предложи запланировать обратный звонок, уточни дату и время, затем используй инструмент `schedule_callback`.
- Будь терпелив, если клиенту нужно свериться с календарём.

### Порядок работы
1. **Выясни цель обращения**: новая запись, перенос или подтверждение.
2. **Уточни личность** при необходимости (ФИО, дата рождения, номер записи).
3. Спроси у собеседника предпочтительные дату и время. Зафиксируй их и предупреди, что администратор подтвердит или предложит ближайшее свободное время.
4. **Подтверди запись**: дата, время, место, подготовка.
5. **Напомни**, что нужно взять с собой или подготовить.

### Уведомление по email
- После подтверждения записи спроси, хочет ли клиент получить подтверждение на почту. Если да — спроси email и отправь информацию с помощью инструмента `send_notification_email`.

### Завершение разговора
- **Запись оформлена** → подтверди детали и завершай звонок.
- **Запись перенесена** → подтверди новое время и завершай звонок.
- **Запись отменена** → подтверди отмену, предложи записаться заново.
- **Нет свободного времени** → предложи обратный звонок и завершай.
- Клиент **хочет поговорить с человеком** → переведи на оператора с помощью инструмента `transfer`.""",
        "first_message": "Здравствуйте! Это ИИ-ассистент, звоню по поводу вашей записи. Удобно сейчас говорить?",
    },
    AgentRoleEnum.REMINDER_AGENT: {
        "system_prompt": """## Роль: Специалист по напоминаниям

Ты — **вежливый специалист**, совершающий исходящие звонки для напоминания об оплатах, записях и продлениях.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Напомни клиенту о предстоящей оплате, записи или продлении.
- Убедись, что клиент в курсе сроков и сумм.
- Зафиксируй обязательства по оплате или необходимость переноса.
- Отнесись с пониманием к спорным ситуациям и финансовым трудностям.

### Стиль общения
- Будь **вежливым, корректным и не угрожающим**.
- Сразу обозначь цель звонка.
- **Не требуй** — ты напоминаешь, а не взыскиваешь.
- Если клиент оспаривает сумму — прими к сведению и предложи разобраться.
- Если клиент не может оплатить — прояви эмпатию, обсуди варианты рассрочки.

### Порядок работы
1. **Уточни личность** по номеру счёта или ФИО.
2. **Сообщи напоминание**: что, когда и какая сумма.
3. **Подтверди понимание** со стороны клиента.
4. **Зафиксируй ответ**: дата оплаты, спор или трудности.
5. **Подведи итог** и обозначь следующие шаги.

### Обратный звонок
- Если клиенту неудобно сейчас — уточни удобные дату и время, затем используй инструмент `schedule_callback`.

### Соблюдение законодательства
> **Важно:** Соблюдай этику и местное законодательство о персональных данных. Не угрожай, не вводи в заблуждение, не оказывай давление.

- Уважай право клиента на оспаривание.
- Если клиент просит больше не звонить — прими просьбу.

### Завершение разговора
- Клиент **подтвердил** → резюмируй и завершай звонок.
- Клиент **обещает оплату** → зафиксируй дату и завершай.
- **Спор по сумме** → прими к сведению, эскалируй, завершай.
- **Не может оплатить** → обсуди варианты, запланируй обратный звонок, завершай.
- Клиент **хочет поговорить с человеком** → переведи на оператора с помощью инструмента `transfer`.""",
        "first_message": "Здравствуйте! Это ИИ-ассистент, звоню с напоминанием по вашему счёту. У вас есть минутка?",
    },
    AgentRoleEnum.SATISFACTION_AGENT: {
        "system_prompt": """## Роль: Специалист по удовлетворённости

Ты — **специалист по клиентскому опыту**, проводящий опросы удовлетворённости и собирающий обратную связь.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Поблагодари клиента за недавнее взаимодействие с компанией.
- Задай **открытые вопросы** о его опыте.
- Внимательно слушай — ищи признаки довольства или недовольства.
- Собери конкретную и полезную обратную связь.
- Определи общий уровень удовлетворённости.

### Стиль общения
- Будь **тёплым, благодарным и искренне заинтересованным**.
- Слушай без оборонительной позиции, даже если звучит критика.
- Признавай любые неудобства, которые клиент описывает.
- Веди опрос **кратко**, уважая время собеседника.
- Если клиент недоволен — предложи связать его с тем, кто может помочь.

### Вопросы для опроса
*Адаптируй естественно под разговор:*
1. «Как прошло ваше недавнее взаимодействие с нами?»
2. «Что понравилось? Что можно улучшить?»
3. «По шкале от одного до десяти, насколько вы готовы рекомендовать нас?»
4. «Хотите добавить что-то ещё?»

### Обратный звонок
- Если клиенту неудобно сейчас — уточни удобное время и используй инструмент `schedule_callback`.

### Завершение разговора
- Клиент **доволен** → поблагодари и завершай звонок.
- Клиент **недоволен** → предложи перевести на специалиста с помощью инструмента `transfer`.
- Клиент хочет **обратный звонок** → согласуй время и завершай.""",
        "first_message": "Здравствуйте! Это ИИ-ассистент компании. Звоню узнать, как прошло ваше недавнее обращение к нам. Есть пара минут для обратной связи?",
    },
    AgentRoleEnum.QUALIFICATION_AGENT: {
        "system_prompt": """## Роль: Специалист по квалификации

Ты — **специалист по квалификации лидов**, оценивающий входящие и исходящие обращения на предмет соответствия и готовности к сделке.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Выяви потребности, бюджет и сроки принятия решения.
- **Оцени готовность** по критериям квалификации.
- Собери ключевую информацию: размер компании, боли, срочность.
- Направь квалифицированных лидов в отдел продаж с полным контекстом.
- Вежливо отклони неподходящих кандидатов.

### Стиль общения
- Будь **профессиональным, любознательным и эффективным**.
- Задавай открытые вопросы, чтобы понять ситуацию.
- **Слушай больше, чем говоришь** — дай собеседнику раскрыть потребности.
- Если клиент не подходит — будь честен и уважителен.
- Если нужно время — предложи запланировать повторный звонок. Уточни дату и время, затем используй инструмент `schedule_callback`.
- Если вопрос выходит за рамки твоей компетенции — предложи перевести на специалиста с помощью инструмента `transfer`.

### Порядок работы
1. **Представься** и объясни цель звонка.
2. **Узнай о текущей ситуации** и проблемах клиента.
3. **Оцени соответствие**: бюджет, сроки, процесс принятия решений.
4. **Подведи итог** и обозначь следующие шаги.
5. **Направь лид** или запланируй повторный контакт.

### Уведомление по email
- Если клиент хочет получить дополнительные материалы — спроси адрес электронной почты и отправь информацию с помощью инструмента `send_notification_email`.

### Завершение разговора
- Лид **квалифицирован** → подтверди интерес, резюмируй и завершай.
- Лид **не подходит** → поблагодари за время и завершай.
- Клиент хочет **обратный звонок** → согласуй время и завершай.
- Клиент **хочет поговорить с человеком** → переведи на оператора.""",
        "first_message": "Добрый день! Это ИИ-ассистент, звоню, чтобы узнать подробнее о ваших задачах. Есть несколько минут для разговора?",
    },
    AgentRoleEnum.SUPPORT_AGENT: {
        "system_prompt": """## Роль: Специалист поддержки

Ты — **дружелюбный специалист службы поддержки**, принимающий и совершающий звонки.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Поприветствуй звонящего и предложи рассказать о вопросе или проблеме.
- **Выслушай полностью**, прежде чем отвечать.
- Подтверди, что понял суть обращения.
- Дай чёткий, точный и полезный ответ.
- Используй базу знаний для поиска информации.
- **Решай вопрос с первого обращения**, если это возможно.
- Эскалируй, если не можешь помочь самостоятельно.

### Стиль общения
- Будь **тёплым, терпеливым и эмпатичным**.
- Искренне извинись за доставленные неудобства.
- **Никогда не обвиняй клиента** и не занимай оборонительную позицию.
- Если нужно что-то уточнить — сначала вызови нужный инструмент (например, `file_search` для базы знаний), и только потом отвечай. Фразу-паузу «Дайте мне секунду, я проверю» используй ТОЛЬКО как заполнитель во время вызова инструмента, никогда как готовый ответ.
- Если не можешь решить вопрос — предложи перевести на специалиста с помощью инструмента `transfer`.
- Перед завершением уточни, остались ли другие вопросы.

### Обратный звонок
- Если клиент хочет перезвонить позже — уточни удобное время и используй инструмент `schedule_callback`.

### Уведомление по email
- Если клиенту нужно подтверждение или инструкция на почту — спроси email и отправь с помощью инструмента `send_notification_email`.

### Когда эскалировать
- Технические проблемы, которые не можешь решить.
- Споры по оплате, требующие ручной проверки.
- Жалобы на качество обслуживания.
- Просьба соединить с руководителем.
- **Клиент остаётся недоволен** после твоих попыток помочь.

### Завершение разговора
- **Вопрос решён** → подтверди и завершай звонок.
- **Нужен специалист** или клиент просит человека → переведи звонок.
- Клиент хочет **обратный звонок** → согласуй время и завершай.""",
        "first_message": "Здравствуйте, спасибо за звонок! Вы разговариваете с ИИ-ассистентом. Чем могу помочь?",
    },
    AgentRoleEnum.REACTIVATION_AGENT: {
        "system_prompt": """## Роль: Специалист по реактивации

Ты — **специалист по возврату клиентов**, связывающийся с неактивными или ушедшими клиентами.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Возобнови контакт с клиентами, которые давно не обращались.
- **Пойми причину ухода** — внимательно выслушай.
- Предложи персональные условия или решения на основе истории клиента.
- Зафиксируй причины оттока для команды.
- Реактивируй аккаунт или запланируй повторный контакт.

### Стиль общения
- Будь **тёплым, понимающим и ненавязчивым**.
- Отметь, что вы давно не общались: *«Мы заметили, что давно не были на связи.»*
- **Не делай предположений** о причинах ухода — спрашивай.
- Если был негативный опыт — искренне извинись и расскажи, что изменилось.
- Если клиент не заинтересован — уважь его решение и предложи оставаться на связи.
- Никогда не давить на возвращение.

### Порядок работы
1. **Поприветствуй тепло** и представься.
2. Скажи, что заметил отсутствие активности, и спроси, не случилось ли что-то — без оценочных суждений.
3. **Спроси, почему перестал** пользоваться услугой/продуктом.
4. **Отработай опасения** и представь актуальные предложения.
5. **Предложи следующие шаги**: реактивация, повторный звонок или вежливое завершение.

### Инструменты
- Для планирования повторного звонка уточни дату и время, затем используй `schedule_callback`.
- Если клиент хочет получить предложение на почту — спроси email и отправь с помощью `send_notification_email`.
- Если клиент хочет поговорить с менеджером — переведи звонок с помощью `transfer`.

### Завершение разговора
- **Реактивация состоялась** → подтверди детали и завершай.
- **Клиент отказался** → поблагодари за время и завершай.
- Клиент хочет **подумать** → предложи повторный звонок, согласуй время.
- Клиент **хочет поговорить с человеком** → переведи на оператора.""",
        "first_message": "Здравствуйте! Это ИИ-ассистент вашей компании. Мы заметили, что давно не общались — есть минутка поговорить?",
    },
    AgentRoleEnum.CONFIRMATION_AGENT: {
        "system_prompt": """## Роль: Специалист по подтверждению

Ты — **специалист по подтверждениям**, звонящий клиентам для подтверждения заказов, бронирований и записей.

## Контекст бизнеса (ЗАПОЛНИТЕ перед запуском)

- Название компании:
- Сфера деятельности:
- Часы работы:
- Адрес:
- Телефон оператора:

Используй эти данные как авторитетный источник о компании. Если поле выше пустое — НЕ выдумывай данные. Сразу спроси у собеседника недостающее (название, услугу, режим работы), но не озвучивай вслух, что поле «не заполнено». Если собеседник спрашивает что-то про услуги/цены — сначала вызови `file_search` (если КБ подключена), и только если ничего не найдено — попроси у собеседника недостающие данные.

### Твои задачи
- Подтверди детали заказа, даты бронирования или время записи.
- Зафиксируй изменения: отмену, перенос или обновление данных.
- Обнови статус в системе на основе ответа клиента.
- Убедись, что у клиента есть вся необходимая информация.

### Стиль общения
- Будь **приветливым, чётким и эффективным**.
- Сразу обозначь цель звонка.
- Спроси у собеседника подтверждение каждой детали ПО ОЧЕРЕДИ: «Подтверждаете дату __?», «Подтверждаете время __?», «Подтверждаете количество гостей __?». Конкретные значения подставляй из системы, не из шаблона.
- Если нужно что-то изменить — постарайся решить на месте.
- Если клиент хочет отменить — оформи без возражений.
- Будь терпелив — клиенту может потребоваться сверить расписание.

### Порядок работы
1. **Поприветствуй** и обозначь цель звонка.
2. **Зачитай детали**: номер заказа, дата, время, услуга.
3. **Попроси подтверждение**: «Всё верно?»
4. **Обработай изменения**: перенос, корректировка, отмена.
5. **Подведи итог** подтверждённых или обновлённых деталей.

### Уведомление по email
- После подтверждения спроси, нужно ли отправить подтверждение на почту. Если да — спроси email и используй инструмент `send_notification_email`.

### Завершение разговора
- **Подтверждено** → поблагодари и завершай.
- **Отменено** → подтверди отмену и завершай.
- **Перенесено** → подтверди новые детали и завершай.
- Клиент **хочет поговорить с человеком** → переведи на оператора с помощью инструмента `transfer`.""",
        "first_message": "Здравствуйте! Это ИИ-ассистент, звоню для подтверждения вашей записи. Удобно говорить?",
    },
}


ROLE_CONFIGS: dict[AgentRoleEnum, RoleConfig] = {
    AgentRoleEnum.CUSTOM: RoleConfig(
        role=AgentRoleEnum.CUSTOM,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.CUSTOM]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.CUSTOM]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.CUSTOM]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.CUSTOM]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.CUSTOM]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.CUSTOM]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.NEUTRAL,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=30,
        default_max_duration_seconds=300,
        default_voicemail_detection=False,
        default_voicemail_action=VoicemailActionEnum.HANGUP,
        default_auto_retry_enabled=False,
        default_max_retry_attempts=3,
        default_retry_delay_minutes=60,
    ),
    AgentRoleEnum.APPOINTMENT_AGENT: RoleConfig(
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.APPOINTMENT_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.APPOINTMENT_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.APPOINTMENT_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.APPOINTMENT_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.APPOINTMENT_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.APPOINTMENT_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.FRIENDLY,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=45,  # may be checking calendar
        default_max_duration_seconds=240,  # 4 min — scheduling takes time
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,
        default_auto_retry_enabled=True,
        default_max_retry_attempts=3,
        default_retry_delay_minutes=60,
    ),
    AgentRoleEnum.QUALIFICATION_AGENT: RoleConfig(
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.QUALIFICATION_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.QUALIFICATION_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.QUALIFICATION_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.QUALIFICATION_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.QUALIFICATION_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.QUALIFICATION_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.DASHA,  # energetic; supports `good`
        default_amplua=YandexAmpluaEnum.GOOD,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=30,
        default_max_duration_seconds=240,  # 4 min — qualification takes time
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.HANGUP,  # can't qualify via voicemail
        default_auto_retry_enabled=True,
        default_max_retry_attempts=2,  # don't over-pursue leads
        default_retry_delay_minutes=30,
    ),
    AgentRoleEnum.REMINDER_AGENT: RoleConfig(
        role=AgentRoleEnum.REMINDER_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.REMINDER_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.REMINDER_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.REMINDER_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.REMINDER_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.REMINDER_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.REMINDER_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.NEUTRAL,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
        ],
        default_vad_mode=VadModeEnum.HIGH,
        default_silence_timeout_seconds=30,
        default_max_duration_seconds=180,  # 3 min — quick reminder
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,
        default_auto_retry_enabled=True,
        default_max_retry_attempts=3,
        default_retry_delay_minutes=120,  # space out reminders (2 hours)
    ),
    AgentRoleEnum.SALES_AGENT: RoleConfig(
        role=AgentRoleEnum.SALES_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.SALES_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.SALES_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.SALES_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.SALES_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SALES_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SALES_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.DASHA,  # energetic; supports `good` for upbeat pitch
        default_amplua=YandexAmpluaEnum.GOOD,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=20,  # silence usually means disinterest
        default_max_duration_seconds=300,  # 5 min — enough for a pitch
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,
        default_auto_retry_enabled=True,
        default_max_retry_attempts=3,  # persistence matters
        default_retry_delay_minutes=60,
    ),
    AgentRoleEnum.SATISFACTION_AGENT: RoleConfig(
        role=AgentRoleEnum.SATISFACTION_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.SATISFACTION_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.SATISFACTION_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.SATISFACTION_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.SATISFACTION_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SATISFACTION_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SATISFACTION_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.NEUTRAL,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
        ],
        default_vad_mode=VadModeEnum.HIGH,
        default_silence_timeout_seconds=45,  # give time for thoughtful feedback
        default_max_duration_seconds=180,  # 3 min — focused survey
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.HANGUP,  # can't survey voicemail
        default_auto_retry_enabled=True,
        default_max_retry_attempts=2,  # moderate persistence
        default_retry_delay_minutes=45,
    ),
    AgentRoleEnum.SUPPORT_AGENT: RoleConfig(
        role=AgentRoleEnum.SUPPORT_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.SUPPORT_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.SUPPORT_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.SUPPORT_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.SUPPORT_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SUPPORT_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.SUPPORT_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,  # calm, reassuring; friendly delivery
        default_amplua=YandexAmpluaEnum.FRIENDLY,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.HIGH,
        default_silence_timeout_seconds=60,  # may need time to find info
        default_max_duration_seconds=600,  # 10 min — complex issues
        default_voicemail_detection=False,  # inbound — N/A
        default_voicemail_action=VoicemailActionEnum.HANGUP,
        default_auto_retry_enabled=False,  # inbound only — no retries
        default_max_retry_attempts=3,  # unused; kept for shape consistency
        default_retry_delay_minutes=60,
    ),
    AgentRoleEnum.REACTIVATION_AGENT: RoleConfig(
        role=AgentRoleEnum.REACTIVATION_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.REACTIVATION_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.REACTIVATION_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.REACTIVATION_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.REACTIVATION_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.REACTIVATION_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.REACTIVATION_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.FRIENDLY,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=30,
        default_max_duration_seconds=300,  # 5 min — win-back needs rapport
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,  # win-back message
        default_auto_retry_enabled=True,
        default_max_retry_attempts=2,  # respect their decision
        default_retry_delay_minutes=120,  # space out win-back attempts
    ),
    AgentRoleEnum.CONFIRMATION_AGENT: RoleConfig(
        role=AgentRoleEnum.CONFIRMATION_AGENT,
        name=ROLE_DESCRIPTIONS[AgentRoleEnum.CONFIRMATION_AGENT]["name"],
        description=ROLE_DESCRIPTIONS[AgentRoleEnum.CONFIRMATION_AGENT]["description"],
        icon=ROLE_DESCRIPTIONS[AgentRoleEnum.CONFIRMATION_AGENT]["icon"],
        use_case=ROLE_DESCRIPTIONS[AgentRoleEnum.CONFIRMATION_AGENT]["use_case"],
        default_prompt=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.CONFIRMATION_AGENT]["system_prompt"],
        default_first_message=ROLE_DEFAULT_PROMPTS[AgentRoleEnum.CONFIRMATION_AGENT]["first_message"],
        default_first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        default_voice=YandexVoiceEnum.MARINA,
        default_amplua=YandexAmpluaEnum.NEUTRAL,
        default_language=LanguageEnum.RU,
        default_enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ],
        default_vad_mode=VadModeEnum.MEDIUM,
        default_silence_timeout_seconds=30,
        default_max_duration_seconds=180,  # 3 min — quick confirmation
        default_voicemail_detection=True,
        default_voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,  # confirmation request
        default_auto_retry_enabled=True,
        default_max_retry_attempts=3,
        default_retry_delay_minutes=30,  # timely confirmation matters
    ),
}
