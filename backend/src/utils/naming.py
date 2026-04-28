from collections.abc import Awaitable, Callable


async def generate_clone_name(
    base_name: str,
    check_exists: Callable[[str], Awaitable[bool]],
    max_length: int,
) -> str:
    # Returns "<name> (clone N)" with N ≤ 100. Raises ValueError if no unique name found.
    max_suffix_len = len(" (clone 100)")
    truncated = base_name[: max_length - max_suffix_len]

    candidate = f"{truncated} (clone)"
    if not await check_exists(candidate):
        return candidate

    for counter in range(2, 101):
        candidate = f"{truncated} (clone {counter})"
        if not await check_exists(candidate):
            return candidate

    raise ValueError("Unable to generate a unique clone name")
