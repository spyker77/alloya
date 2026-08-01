from typing import Any

TEST_MARKER = "[ТЕСТ]"
MARKABLE_FIELDS = ("title", "subject", "comment", "comments", "description")
NAME_FIELDS = ("fullname", "name", "first_name", "client_name")
DESTRUCTIVE_REFUSED_MESSAGE = (
    "Это тестовый звонок из личного кабинета, поэтому я не могу изменять или отменять "
    "существующие записи — в реальном звонке это сработает."
)
MCP_WRITE_REFUSED_MESSAGE = (
    "Это тестовый звонок из личного кабинета, поэтому я не могу выполнять действия во внешних "
    "системах — в реальном звонке это сработает."
)


def mark_test_arguments(arguments: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    for field in MARKABLE_FIELDS:
        value = arguments.get(field)
        if isinstance(value, str) and value.strip() and not value.startswith(TEST_MARKER):
            return {**arguments, field: f"{TEST_MARKER} {value}"}
        if field in properties and not value:
            return {**arguments, field: TEST_MARKER}

    for field in NAME_FIELDS:
        value = arguments.get(field)
        if isinstance(value, str) and value.strip() and not value.startswith(TEST_MARKER):
            return {**arguments, field: f"{TEST_MARKER} {value}"}
    return arguments
