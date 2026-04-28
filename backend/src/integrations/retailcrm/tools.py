from src.ai.tool_definitions import ToolDefinition

RETAILCRM_TOOL_PREFIX = "retailcrm_"


CREATE_ORDER = ToolDefinition(
    name="retailcrm_create_order",
    description=(
        "Create an order in retailCRM from the current call. Use this when the caller "
        "is ready to purchase or place a delivery request and you have their name, "
        "phone and what they want. Free-form items go into 'comment'."
    ),
    parameters={
        "type": "object",
        "properties": {
            "first_name": {
                "type": "string",
                "description": "Caller's first name (or full name if surname is unknown).",
            },
            "last_name": {
                "type": "string",
                "description": "Caller's last name. Omit if unknown.",
            },
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 (e.g. +79991234567).",
            },
            "email": {
                "type": "string",
                "description": "Optional email address provided by the caller.",
            },
            "comment": {
                "type": "string",
                "description": (
                    "Free-form notes describing what the caller wants — products, "
                    "quantity, delivery address, urgency. Shown to the operator."
                ),
            },
        },
        "required": ["first_name", "phone"],
    },
)


FIND_CUSTOMER = ToolDefinition(
    name="retailcrm_find_customer",
    description=(
        "Look up an existing retailCRM customer by phone number. Use this at the "
        "start of an inbound call to greet returning customers by name and avoid "
        "creating duplicates. Returns the customer's name and id, or a 'not found' "
        "message."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 (e.g. +79991234567).",
            },
        },
        "required": ["phone"],
    },
)


LOG_CALL_NOTE = ToolDefinition(
    name="retailcrm_log_call_note",
    description=(
        "Log a call summary as a retailCRM task so the operator sees what was "
        "discussed. Use this at the end of an informational call when no order "
        "is placed but the team should still have a record."
    ),
    parameters={
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "description": "Short headline, e.g. 'Запрос по доставке'.",
            },
            "description": {
                "type": "string",
                "description": "Full notes about what the caller asked and what was answered.",
            },
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 — used to attach the task to a customer.",
            },
        },
        "required": ["subject", "description"],
    },
)


RETAILCRM_TOOLS = (
    CREATE_ORDER,
    FIND_CUSTOMER,
    LOG_CALL_NOTE,
)
