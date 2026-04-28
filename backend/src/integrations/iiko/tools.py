from src.ai.tool_definitions import ToolDefinition

IIKO_TOOL_PREFIX = "iiko_"


FIND_CUSTOMER = ToolDefinition(
    name="iiko_find_customer",
    description=(
        "Look up an existing iiko guest by phone number. Use this at the "
        "start of an inbound call to a restaurant or cafe to greet returning "
        "guests by name and avoid creating duplicates. Returns the guest's "
        "name and id, or a 'not found' message."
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


CREATE_GUEST = ToolDefinition(
    name="iiko_create_guest",
    description=(
        "Create or update a guest in iiko's loyalty database. Use this when "
        "a new caller introduces themselves so the next call recognises them. "
        "Safe to call even if the guest already exists — iiko will merge by "
        "phone number."
    ),
    parameters={
        "type": "object",
        "properties": {
            "first_name": {
                "type": "string",
                "description": "Guest's first name.",
            },
            "last_name": {
                "type": "string",
                "description": "Guest's last name. Omit if unknown.",
            },
            "phone": {
                "type": "string",
                "description": "Phone in E.164 (e.g. +79991234567).",
            },
        },
        "required": ["first_name", "phone"],
    },
)


IIKO_TOOLS = (
    FIND_CUSTOMER,
    CREATE_GUEST,
)
