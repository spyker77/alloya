from src.ai.tool_definitions import ToolDefinition

BITRIX24_TOOL_PREFIX = "bitrix24_"


CREATE_LEAD = ToolDefinition(
    name="bitrix24_create_lead",
    writes_external=True,
    description=(
        "Завести в Bitrix24 новый лид по текущему звонку. "
        "Вызывайте, когда звонящий заинтересовался товаром или услугой и нужно, чтобы "
        "отдел продаж связался с ним. Перед вызовом обязательно узнайте имя и телефон, "
        "а весь контекст (о чём именно спрашивали, насколько срочно) передайте в 'comments'."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": (
                    "Короткий заголовок лида, который видно на доске Bitrix24, например «Запрос на страховку — Иван Иванов»."
                ),
            },
            "name": {
                "type": "string",
                "description": "Имя звонящего (или имя и фамилия целиком, если фамилия неизвестна).",
            },
            "last_name": {
                "type": "string",
                "description": "Фамилия звонящего. Не передавайте, если она неизвестна.",
            },
            "phone": {
                "type": "string",
                "description": "Телефон звонящего в формате E.164 (например, +79991234567).",
            },
            "email": {
                "type": "string",
                "description": "Необязательный адрес электронной почты, если звонящий его назвал.",
            },
            "comments": {
                "type": "string",
                "description": (
                    "Произвольные заметки для оператора: что нужно звонящему, "
                    "удобное время для обратного звонка, упомянутые названия товаров и тому подобное."
                ),
            },
        },
        "required": ["title", "name", "phone"],
    },
)


FIND_CONTACT = ToolDefinition(
    name="bitrix24_find_contact",
    writes_external=False,
    description=(
        "Найти в Bitrix24 существующий контакт по телефону. "
        "Вызывайте в начале входящего звонка, чтобы обратиться к постоянному клиенту "
        "по имени и не плодить дубли лидов. Возвращает имя и идентификатор контакта "
        "либо сообщение о том, что ничего не нашлось."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Телефон звонящего в формате E.164 (например, +79991234567).",
            },
        },
        "required": ["phone"],
    },
)


LOG_CALL_NOTE = ToolDefinition(
    name="bitrix24_log_call_note",
    writes_external=True,
    description=(
        "Зафиксировать итог разговора отдельным делом в Bitrix24, чтобы оператор видел, "
        "о чём шла речь. Вызывайте в конце справочного звонка, когда лид не нужен, но "
        "у команды всё равно должен остаться след. Поле 'subject' видно в ленте дел, "
        "а полный текст заметки идёт в 'description'. Телефон обязателен: Bitrix24 "
        "привязывает дело к контакту или лиду с этим номером. Если ни того ни другого "
        "нет, инструмент ничего не изменит и прямо об этом сообщит — тогда сначала "
        "вызовите bitrix24_create_lead, а уже потом сохраните заметку."
    ),
    parameters={
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "description": "Короткий заголовок, например «Вопрос по гарантийному обслуживанию».",
            },
            "description": {
                "type": "string",
                "description": "Полный текст заметки: о чём спросил звонящий и что ему ответили.",
            },
            "phone": {
                "type": "string",
                "description": (
                    "Телефон звонящего в формате E.164 (например, +79991234567) — дело будет привязано "
                    "к контакту или лиду, у которого уже есть этот номер."
                ),
            },
        },
        "required": ["subject", "description", "phone"],
    },
)


BITRIX24_TOOLS = (
    CREATE_LEAD,
    FIND_CONTACT,
    LOG_CALL_NOTE,
)
