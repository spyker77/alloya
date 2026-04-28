from src.ai.tool_definitions import ToolDefinition

YCLIENTS_TOOL_PREFIX = "yclients_"


SEARCH_SERVICES = ToolDefinition(
    name="yclients_search_services",
    description=(
        "List services available for booking at the salon connected via YCLIENTS. "
        "Use this when the caller asks what procedures are offered, how much they cost, "
        "or how long they take. Always call this before quoting a price or duration — "
        "never invent service details from general knowledge."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Optional case-insensitive substring filter. Pass the procedure name "
                    "the caller mentioned (e.g. 'маникюр'). Omit to list everything."
                ),
            },
        },
    },
)

FIND_AVAILABLE_SLOTS = ToolDefinition(
    name="yclients_find_available_slots",
    description=(
        "Find free booking slots for a given service on a specific date. "
        "Use this after the caller has chosen a service and proposed a date or "
        "time window. Always confirm the date with the caller before calling. "
        "Returns time slots that the caller can pick from."
    ),
    parameters={
        "type": "object",
        "properties": {
            "service_id": {
                "type": "integer",
                "description": "YCLIENTS service id returned by yclients_search_services.",
            },
            "date": {
                "type": "string",
                "description": "Target date in ISO format (YYYY-MM-DD).",
            },
            "staff_id": {
                "type": "integer",
                "description": "Optional staff member id to constrain the search.",
            },
        },
        "required": ["service_id", "date"],
    },
)

BOOK_APPOINTMENT = ToolDefinition(
    name="yclients_book_appointment",
    description=(
        "Create a booking for the caller in YCLIENTS. "
        "You MUST collect: full name, phone in international format, the service id "
        "(from yclients_search_services), and the exact start datetime (from "
        "yclients_find_available_slots). Confirm every detail with the caller before "
        "calling this tool — bookings are real and visible in the salon's calendar."
    ),
    parameters={
        "type": "object",
        "properties": {
            "service_id": {
                "type": "integer",
                "description": "YCLIENTS service id.",
            },
            "staff_id": {
                "type": "integer",
                "description": "Optional staff member id. Omit to let YCLIENTS auto-assign.",
            },
            "datetime": {
                "type": "string",
                "description": "Slot start datetime in ISO 8601 (e.g. 2026-04-15T11:00:00).",
            },
            "fullname": {
                "type": "string",
                "description": "Caller's full name as they pronounced it.",
            },
            "phone": {
                "type": "string",
                "description": "Caller's phone in E.164 (e.g. +79991234567).",
            },
            "email": {
                "type": "string",
                "description": "Optional email to receive the confirmation.",
            },
        },
        "required": ["service_id", "datetime", "fullname", "phone"],
    },
)


YCLIENTS_TOOLS = (
    SEARCH_SERVICES,
    FIND_AVAILABLE_SLOTS,
    BOOK_APPOINTMENT,
)
