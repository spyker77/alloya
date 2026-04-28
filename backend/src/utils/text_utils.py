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
    """Pick the Russian plural form for an integer ``count``.

    Matches CLDR categories: ``one`` (1, 21, 31…; NOT 11), ``few`` (2–4,
    22–24…; NOT 12–14), ``many`` (0, 5–20, 25–30, 11–14…). Keeps the
    backend's few Russian-facing strings (leaderboards, notifications)
    grammatically correct without pulling in a full i18n framework.
    """
    n = abs(count) % 100
    n1 = n % 10
    if 11 <= n <= 14:
        return many
    if n1 == 1:
        return one
    if 2 <= n1 <= 4:
        return few
    return many
