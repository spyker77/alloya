from src.ai.tool_definitions import ToolDefinition

BITRIX24_TOOL_PREFIX = "bitrix24_"


CREATE_LEAD = ToolDefinition(
    name="bitrix24_create_lead",
    description=(
        "Create a CRM lead in Bitrix24 from the current call. "
        "Use this when the caller is interested in a product or service and you need "
        "the sales team to follow up. Always collect a name and phone before calling, "
        "and pass any context (product they asked about, urgency) in 'comments'."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": (
                    "Short lead title shown in the Bitrix24 board, e.g. 'Запрос на страховку — Иван Иванов'."
                ),
            },
            "name": {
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
            "comments": {
                "type": "string",
                "description": (
                    "Free-form notes the operator should see — what the caller wants, "
                    "preferred callback time, mentioned product names, etc."
                ),
            },
        },
        "required": ["title", "name", "phone"],
    },
)


FIND_CONTACT = ToolDefinition(
    name="bitrix24_find_contact",
    description=(
        "Look up an existing Bitrix24 contact by phone number. "
        "Use this at the start of an inbound call to greet returning customers by "
        "name and avoid creating duplicate leads. Returns the contact's name and id "
        "or a 'not found' message."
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
    name="bitrix24_log_call_note",
    description=(
        "Log a call summary as a Bitrix24 activity so the operator sees what was "
        "discussed. Use this at the end of an informational call when no lead is "
        "needed but the team should still have a record. The 'subject' is shown in "
        "the activity feed; the 'description' carries the full notes."
    ),
    parameters={
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "description": "Short headline, e.g. 'Звонок по поводу записи на сервис'.",
            },
            "description": {
                "type": "string",
                "description": "Full notes about what the caller asked and what was answered.",
            },
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 — used to attach the activity to a contact.",
            },
        },
        "required": ["subject", "description"],
    },
)


BITRIX24_TOOLS = (
    CREATE_LEAD,
    FIND_CONTACT,
    LOG_CALL_NOTE,
)
