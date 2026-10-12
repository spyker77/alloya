from src.ai.tool_definitions import ToolDefinition

RETAILCRM_TOOL_PREFIX = "retailcrm_"


CREATE_ORDER = ToolDefinition(
    name="retailcrm_create_order",
    writes_external=True,
    description=(
        "Оформить новый заказ в retailCRM по итогам текущего звонка. Используйте, когда собеседник "
        "готов купить или просит доставку, а у вас уже есть его имя, телефон и понимание того, что "
        "именно ему нужно. Перечень позиций в свободной форме кладите в 'comment'. Если "
        "retailcrm_find_customer уже вернул id для этого собеседника, передайте его в 'customer_id' — "
        "тогда заказ привяжется к его существующей карточке покупателя."
    ),
    parameters={
        "type": "object",
        "properties": {
            "first_name": {
                "type": "string",
                "description": "Имя собеседника (или имя и фамилия целиком, если фамилия отдельно неизвестна).",
            },
            "last_name": {
                "type": "string",
                "description": "Фамилия собеседника. Опустите, если она неизвестна.",
            },
            "phone": {
                "type": "string",
                "description": "Телефон собеседника в формате E.164 (например, +70001234567).",
            },
            "email": {
                "type": "string",
                "description": "Необязательный адрес электронной почты, названный собеседником.",
            },
            "comment": {
                "type": "string",
                "description": (
                    "Заметки в свободной форме о том, что нужно собеседнику: товары, количество, "
                    "адрес доставки, срочность. Их увидит оператор."
                ),
            },
            "customer_id": {
                "type": "integer",
                "description": (
                    "Id покупателя в retailCRM, возвращённый инструментом retailcrm_find_customer. "
                    "Передавайте только для собеседника, которого вы уже нашли; для нового собеседника "
                    "опустите — retailCRM заведёт покупателя из самого заказа."
                ),
            },
        },
        "required": ["first_name", "phone"],
    },
)


FIND_CUSTOMER = ToolDefinition(
    name="retailcrm_find_customer",
    writes_external=False,
    description=(
        "Найти существующего покупателя в retailCRM по номеру телефона, если эти данные нужны "
        "для текущей просьбы или обслуживания, предусмотренного инструкциями компании. "
        "Возвращает имя и id покупателя либо сообщение о том, что совпадений нет. Если создание заказа "
        "предусмотрено просьбой собеседника или инструкциями компании, передайте этот id "
        "в retailcrm_create_order как 'customer_id'."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Телефон собеседника в формате E.164 (например, +70001234567).",
            },
        },
        "required": ["phone"],
    },
)


LOG_CALL_NOTE = ToolDefinition(
    name="retailcrm_log_call_note",
    writes_external=True,
    description=(
        "Зафиксировать итог разговора отдельной задачей в retailCRM, чтобы оператор видел, о чём "
        "шла речь. Используйте, если сохранение итога предусмотрено просьбой собеседника "
        "или инструкциями компании."
    ),
    parameters={
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "description": "Короткий заголовок, например 'Запрос по доставке'.",
            },
            "description": {
                "type": "string",
                "description": "Подробные заметки о том, что спросил собеседник и что ему ответили.",
            },
            "phone": {
                "type": "string",
                "description": (
                    "Телефон собеседника в формате E.164. Если найден подходящий покупатель, задача "
                    "привязывается к нему; иначе сохраняется с телефоном без связи с карточкой покупателя."
                ),
            },
        },
        "required": ["subject", "description"],
    },
)


ORDER_STATUS = ToolDefinition(
    name="retailcrm_order_status",
    writes_external=False,
    description=(
        "Узнать, на каком этапе находится ранее размещённый заказ, и сообщить это собеседнику. "
        "Используйте при вопросах «где мой заказ?», «когда привезёте?» и «заказ готов?». Если "
        "собеседник продиктовал номер заказа, передайте его; иначе поиск идёт по его телефону — "
        "среди самых свежих обращений."
    ),
    parameters={
        "type": "object",
        "properties": {
            "order_number": {
                "type": "string",
                "description": "Номер заказа, если собеседник его продиктовал.",
            },
            "phone": {
                "type": "string",
                "description": "Телефон собеседника в формате E.164 — используется, когда номер заказа не назван.",
            },
        },
        "required": [],
    },
)


RETAILCRM_TOOLS = (
    CREATE_ORDER,
    FIND_CUSTOMER,
    LOG_CALL_NOTE,
    ORDER_STATUS,
)
