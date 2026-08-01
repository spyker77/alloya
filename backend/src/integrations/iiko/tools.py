from src.ai.tool_definitions import ToolDefinition

IIKO_TOOL_PREFIX = "iiko_"


FIND_CUSTOMER = ToolDefinition(
    name="iiko_find_customer",
    writes_external=False,
    description=(
        "Найти гостя в базе iiko по номеру телефона. Используйте в начале входящего звонка "
        "в ресторан или кафе, чтобы обратиться к постоянному гостю по имени и избежать дубликатов "
        "в базе. Возвращает имя и идентификатор гостя либо сообщение о том, что гость не найден."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Номер телефона собеседника в формате E.164 (например, +79991234567).",
            },
        },
        "required": ["phone"],
    },
)


CREATE_GUEST = ToolDefinition(
    name="iiko_create_guest",
    writes_external=True,
    description=(
        "Сохранить гостя в базе лояльности iiko; сопоставление идёт по номеру телефона. "
        "Используйте, когда новый собеседник представился, — чтобы при следующем звонке его уже узнали. "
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
                "description": "Номер телефона в формате E.164 (например, +79991234567).",
            },
        },
        "required": ["first_name", "phone"],
    },
)


FIND_FREE_TABLES = ToolDefinition(
    name="iiko_find_free_tables",
    writes_external=False,
    description=(
        "Показать, какие столики свободны в нужное время. Вызывайте этот инструмент раньше, "
        "чем iiko_book_table: так вы предложите собеседнику реальный вариант и передадите его "
        "table_id в iiko_book_table. Если свободных столиков нет, предложите ближайшее другое время."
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


BOOK_TABLE = ToolDefinition(
    name="iiko_book_table",
    writes_external=True,
    description=(
        "Забронировать столик. Сначала вызовите iiko_find_free_tables и передайте сюда "
        "возвращённый им table_id. Прежде чем вызывать этот инструмент, повторите собеседнику "
        "время, количество гостей и имя и получите от него явное согласие."
    ),
    parameters={
        "type": "object",
        "properties": {
            "table_id": {
                "type": "string",
                "description": "Идентификатор столика для брони, полученный от iiko_find_free_tables.",
            },
            "datetime": {
                "type": "string",
                "description": "Время начала в формате ISO 8601 по местному времени (например, 2026-05-01T19:00:00).",
            },
            "guests": {"type": "integer", "description": "Количество гостей."},
            "name": {"type": "string", "description": "Имя, на которое бронируется столик."},
            "phone": {
                "type": "string",
                "description": "Номер телефона собеседника в формате E.164 (например, +79991234567).",
            },
            "comment": {
                "type": "string",
                "description": "Необязательная пометка для хостес — детский стульчик, место у окна, повод визита.",
            },
        },
        "required": ["table_id", "datetime", "guests", "name", "phone"],
    },
)


IIKO_TOOLS = (FIND_CUSTOMER, CREATE_GUEST, FIND_FREE_TABLES, BOOK_TABLE)
