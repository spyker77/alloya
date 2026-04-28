from src.ai.tool_definitions import ToolDefinition

AMOCRM_TOOL_PREFIX = "amocrm_"


CREATE_LEAD = ToolDefinition(
    name="amocrm_create_lead",
    description=(
        "Create a sales lead in amoCRM with the caller as the embedded contact. "
        "Use this when the caller expresses buying intent and you need the sales "
        "team to follow up. Always collect a name and phone before calling. The "
        "'price' is optional — pass it only when the caller mentioned a budget."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": ("Short lead title shown in the amoCRM pipeline, e.g. 'Запрос на тур — Москва-Сочи'."),
            },
            "name": {
                "type": "string",
                "description": "Caller's first name (or full name if surname is unknown).",
            },
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 (e.g. +79991234567).",
            },
            "price": {
                "type": "integer",
                "description": "Optional deal value in rubles (no decimals).",
            },
            "comment": {
                "type": "string",
                "description": (
                    "Free-form notes the operator should see — what the caller wants, "
                    "preferred callback time, mentioned products, etc."
                ),
            },
        },
        "required": ["title", "name", "phone"],
    },
)


FIND_CONTACT = ToolDefinition(
    name="amocrm_find_contact",
    description=(
        "Look up an existing amoCRM contact by phone, email, or name. "
        "Use this at the start of an inbound call to greet returning customers by "
        "name and avoid creating duplicate leads. Returns the contact's name and id "
        "or a 'not found' message."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Free-form query — phone in E.164, email address, or name. "
                    "Phone matches are most reliable for inbound calls."
                ),
            },
        },
        "required": ["query"],
    },
)


AMOCRM_TOOLS = (
    CREATE_LEAD,
    FIND_CONTACT,
)
