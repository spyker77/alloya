from src.ai.tool_definitions import ToolDefinition

IIKO_TOOL_PREFIX = "iiko_"
RESERVE_MINUTES = 120


FIND_CUSTOMER = ToolDefinition(
    name="iiko_find_customer",
    writes_external=False,
    description=(
        "Найти гостя в базе iiko по номеру телефона, если эти данные нужны для текущей просьбы "
        "или обслуживания, предусмотренного инструкциями компании. "
        "Возвращает имя и идентификатор гостя либо сообщение о том, что гость не найден."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Номер телефона собеседника в формате E.164 (например, +70001234567).",
            },
        },
        "required": ["phone"],
    },
)


CREATE_GUEST = ToolDefinition(
    name="iiko_create_guest",
    writes_external=True,
    destructive=True,
    description=(
        "Сохранить гостя в базе лояльности iiko; сопоставление идёт по номеру телефона. "
        "Используйте, если сохранение данных предусмотрено просьбой собеседника или инструкциями компании; "
        "само по себе знакомство не требует создания карточки. "
        "Если такой номер телефона в iiko уже известен, сохранённое имя остаётся прежним и заполняются "
        "только недостающие поля."
    ),
    parameters={
        "type": "object",
        "properties": {
            "first_name": {
                "type": "string",
                "description": "Имя гостя.",
            },
            "last_name": {
                "type": "string",
                "description": "Фамилия гостя. Пропустите, если она неизвестна.",
            },
            "phone": {
                "type": "string",
                "description": "Номер телефона в формате E.164 (например, +70001234567).",
            },
        },
        "required": ["first_name", "phone"],
    },
)


FIND_FREE_TABLES = ToolDefinition(
    name="iiko_find_free_tables",
    writes_external=False,
    description=(
        f"Показать, какие столики свободны в течение {RESERVE_MINUTES} минут с указанного времени начала. "
        "Инструмент только проверяет доступность, но не оформляет и не передаёт заявку на бронь. "
        "Если свободных столиков нет, можно предложить проверить другое время."
    ),
    parameters={
        "type": "object",
        "properties": {
            "datetime": {
                "type": "string",
                "description": (
                    "Желаемое время начала в формате ISO 8601 по местному времени (например, 2026-05-01T19:00:00)."
                ),
            },
            "guests": {
                "type": "integer",
                "description": "Количество гостей — столики меньшей вместимости не предлагаются.",
            },
        },
        "required": ["datetime", "guests"],
    },
)


IIKO_TOOLS = (FIND_CUSTOMER, CREATE_GUEST, FIND_FREE_TABLES)
