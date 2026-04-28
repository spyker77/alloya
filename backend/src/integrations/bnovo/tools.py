from src.ai.tool_definitions import ToolDefinition

BNOVO_TOOL_PREFIX = "bnovo_"


CHECK_AVAILABILITY = ToolDefinition(
    name="bnovo_check_availability",
    description=(
        "Check room availability in Bnovo PMS for a date range. Use this when "
        "a hotel guest asks whether you have rooms free for specific check-in "
        "and check-out dates. Returns available room types together with the "
        "minimum number of rooms free across the requested period."
    ),
    parameters={
        "type": "object",
        "properties": {
            "date_from": {
                "type": "string",
                "description": "Check-in date in ISO format (YYYY-MM-DD).",
            },
            "date_to": {
                "type": "string",
                "description": (
                    "Check-out date in ISO format (YYYY-MM-DD). Must be after date_from and at most 45 days later."
                ),
            },
        },
        "required": ["date_from", "date_to"],
    },
)


FIND_BOOKING_BY_PHONE = ToolDefinition(
    name="bnovo_find_booking_by_phone",
    description=(
        "Find an existing Bnovo booking by guest phone number within a date "
        "window. Use this at the start of an inbound call to recognise a "
        "returning or upcoming guest by their phone — for example to confirm "
        "their reservation, arrival date and room. Returns the latest matching "
        "booking, or a 'not found' message."
    ),
    parameters={
        "type": "object",
        "properties": {
            "phone": {
                "type": "string",
                "description": "Caller's phone in any format (e.g. +79991234567 or 79991234567).",
            },
            "date_from": {
                "type": "string",
                "description": (
                    "Start of the search window in ISO format (YYYY-MM-DD). Defaults to 30 days ago if omitted."
                ),
            },
            "date_to": {
                "type": "string",
                "description": (
                    "End of the search window in ISO format (YYYY-MM-DD). Defaults to 90 days in the future if omitted."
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
