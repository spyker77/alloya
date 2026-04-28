import re
from typing import Any


def substitute_variables(text: str, variables: dict[str, Any]) -> str:
    # Missing variables → empty string.
    def replacer(match: re.Match) -> str:
        key = match.group(1)
        value = variables.get(key, "")
        return str(value) if value is not None else ""

    return re.sub(r"\{\{(\w+)\}\}", replacer, text)


def pluralize_ru(count: int, one: str, few: str, many: str) -> str:
    n = abs(count) % 100
    n1 = n % 10
    if 11 <= n <= 14:
        return many
    if n1 == 1:
        return one
    if 2 <= n1 <= 4:
        return few
    return many
