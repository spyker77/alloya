from src.ai.tool_definitions import ToolDefinition

YCLIENTS_TOOL_PREFIX = "yclients_"
SERVICES_RESULT_LIMIT = 25


SEARCH_SERVICES = ToolDefinition(
    name="yclients_search_services",
    writes_external=False,
    description=(
        "Показать перечень услуг из прайса салона, подключённого к YCLIENTS. "
        "Вызывайте, когда клиент спрашивает, какие процедуры делают в салоне, "
        "сколько они стоят и сколько длятся. Всегда вызывайте этот инструмент, "
        "прежде чем называть цену или длительность, — не придумывайте детали "
        "услуг из общих знаний."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Необязательный фильтр по части названия, без учёта регистра. "
                    "Передайте название процедуры, которое назвал клиент "
                    f"(например, 'маникюр'). Без фильтра возвращаются первые {SERVICES_RESULT_LIMIT} услуг; "
                    "если список неполный, уточните название для поиска."
                ),
            },
        },
    },
)

FIND_AVAILABLE_SLOTS = ToolDefinition(
    name="yclients_find_available_slots",
    writes_external=False,
    description=(
        "Показать свободные окна в расписании салона по выбранной услуге "
        "на конкретную дату. Вызывайте после того, как клиент выбрал услугу "
        "и назвал день или желаемый интервал времени. Всегда уточняйте дату "
        "у клиента перед вызовом. Возвращает свободные часы, из которых клиент "
        "может выбрать подходящий."
    ),
    parameters={
        "type": "object",
        "properties": {
            "service_id": {
                "type": "integer",
                "description": "Идентификатор услуги в YCLIENTS, полученный от yclients_search_services.",
            },
            "date": {
                "type": "string",
                "description": "Нужная дата в формате ISO (YYYY-MM-DD).",
            },
            "staff_id": {
                "type": "integer",
                "description": "Необязательный идентификатор мастера, чтобы сузить поиск до него.",
            },
        },
        "required": ["service_id", "date"],
    },
)

BOOK_APPOINTMENT = ToolDefinition(
    name="yclients_book_appointment",
    writes_external=True,
    description=(
        "Записать клиента в YCLIENTS. ОБЯЗАТЕЛЬНО соберите: имя и фамилию, "
        "телефон в международном формате, идентификатор услуги "
        "(из yclients_search_services) и точные дату и время начала "
        "(из yclients_find_available_slots). Подтвердите с клиентом каждую деталь "
        "перед вызовом этого инструмента — запись создаётся по-настоящему "
        "и сразу видна в календаре салона."
    ),
    parameters={
        "type": "object",
        "properties": {
            "service_id": {
                "type": "integer",
                "description": "Идентификатор услуги в YCLIENTS.",
            },
            "staff_id": {
                "type": "integer",
                "description": "Идентификатор мастера, если клиент просил конкретного специалиста. Не указывайте, если клиенту подойдёт любой мастер салона.",
            },
            "datetime": {
                "type": "string",
                "description": "Дата и время начала в формате ISO 8601 (например, 2026-04-15T11:00:00).",
            },
            "fullname": {
                "type": "string",
                "description": "Имя и фамилия клиента так, как он их произнёс.",
            },
            "phone": {
                "type": "string",
                "description": "Телефон клиента в формате E.164 (например, +70001234567).",
            },
            "email": {
                "type": "string",
                "description": (
                    "Необязательный адрес электронной почты, передаваемый салону вместе с записью. "
                    "Отправка подтверждения по почте этим инструментом не проверяется."
                ),
            },
        },
        "required": ["service_id", "datetime", "fullname", "phone"],
    },
)


FIND_MY_APPOINTMENT = ToolDefinition(
    name="yclients_find_my_appointment",
    writes_external=False,
    description=(
        "Показать ближайшие визиты клиента, найденные по номеру телефона. "
        "Вызывайте, когда клиент спрашивает, на какой день и час его ждут в салоне, "
        "а также перед тем, как менять или снимать визит: инструмент возвращает "
        "идентификатор record_id, без которого не работают "
        "yclients_reschedule_appointment и yclients_cancel_appointment."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Телефон клиента в формате E.164 (например, +70001234567).",
            },
        },
        "required": ["phone"],
    },
)


RESCHEDULE_APPOINTMENT = ToolDefinition(
    name="yclients_reschedule_appointment",
    writes_external=True,
    destructive=True,
    description=(
        "Перенести уже существующий визит клиента на другое время. Сначала вызовите "
        "yclients_find_my_appointment, чтобы получить record_id, и "
        "yclients_find_available_slots, чтобы убедиться, что новое время свободно. "
        "Проговорите клиенту новые дату и время до вызова этого инструмента."
    ),
    parameters={
        "type": "object",
        "properties": {
            "record_id": {
                "type": "integer",
                "description": "Идентификатор визита, который нужно перенести, из yclients_find_my_appointment.",
            },
            "datetime": {
                "type": "string",
                "description": "Новое время начала в формате ISO 8601 (например, 2026-05-01T15:00:00).",
            },
        },
        "required": ["record_id", "datetime"],
    },
)


CANCEL_APPOINTMENT = ToolDefinition(
    name="yclients_cancel_appointment",
    writes_external=True,
    destructive=True,
    description=(
        "Отменить существующий визит клиента. Сначала вызовите "
        "yclients_find_my_appointment, чтобы получить record_id. Обязательно "
        "проговорите клиенту детали визита и получите от него явное «да» — "
        "действие необратимо, вернуть визит обратно будет нельзя."
    ),
    parameters={
        "type": "object",
        "properties": {
            "record_id": {
                "type": "integer",
                "description": "Идентификатор визита, который нужно отменить, из yclients_find_my_appointment.",
            },
        },
        "required": ["record_id"],
    },
)


YCLIENTS_TOOLS = (
    SEARCH_SERVICES,
    FIND_AVAILABLE_SLOTS,
    BOOK_APPOINTMENT,
    FIND_MY_APPOINTMENT,
    RESCHEDULE_APPOINTMENT,
    CANCEL_APPOINTMENT,
)
