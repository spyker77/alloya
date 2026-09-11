from src.ai.tool_definitions import ToolDefinition

BNOVO_TOOL_PREFIX = "bnovo_"

DEFAULT_BOOKING_LOOKBACK_DAYS = 7
DEFAULT_BOOKING_LOOKAHEAD_DAYS = 30
AVAILABILITY_MAX_DAYS = 45


CHECK_AVAILABILITY = ToolDefinition(
    name="bnovo_check_availability",
    writes_external=False,
    description=(
        "Проверить в системе Bnovo, есть ли в отеле свободное размещение на указанный период. "
        "Используйте, когда собеседник спрашивает, есть ли у вас свободные места на конкретные "
        "даты заезда и выезда. Возвращает доступные категории размещения и минимальное число "
        "свободных вариантов в каждой категории за все запрошенные ночи; сам день выезда "
        "не учитывается."
    ),
    parameters={
        "type": "object",
        "properties": {
            "date_from": {
                "type": "string",
                "description": "Дата заезда в формате ISO (YYYY-MM-DD).",
            },
            "date_to": {
                "type": "string",
                "description": (
                    "Дата выезда в формате ISO (YYYY-MM-DD). Должна быть позже date_from, но не более чем на "
                    f"{AVAILABILITY_MAX_DAYS} дней."
                ),
            },
        },
        "required": ["date_from", "date_to"],
    },
)


FIND_BOOKING_BY_PHONE = ToolDefinition(
    name="bnovo_find_booking_by_phone",
    writes_external=False,
    description=(
        "Найти в системе Bnovo уже оформленное проживание гостя по номеру его телефона в пределах "
        "выбранного периода дат. Используйте в начале входящего звонка, чтобы узнать постоянного или "
        "ожидаемого гостя по номеру телефона — например, чтобы подтвердить факт проживания, дату заезда "
        "и выбранную им категорию. Возвращает подходящее проживание за выбранные даты или сообщение о том, "
        "что ничего не найдено."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Номер телефона собеседника в любом формате (например, +70001234567 или 80001234567).",
            },
            "date_from": {
                "type": "string",
                "description": (
                    "Начало периода поиска в формате ISO (YYYY-MM-DD). Если не указано, используется дата "
                    f"{DEFAULT_BOOKING_LOOKBACK_DAYS} дней назад."
                ),
            },
            "date_to": {
                "type": "string",
                "description": (
                    "Конец периода поиска в формате ISO (YYYY-MM-DD). Если не указано, используется дата через "
                    f"{DEFAULT_BOOKING_LOOKAHEAD_DAYS} дней вперёд."
                ),
            },
        },
        "required": ["phone"],
    },
)


BNOVO_TOOLS = (
    CHECK_AVAILABILITY,
    FIND_BOOKING_BY_PHONE,
)
