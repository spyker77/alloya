from itertools import groupby

from src.handlers.call_helpers.readback import spoken_tokens
from src.utils.phone import CALLBACK_NUMBER_SHAPES


def comparable(text: str) -> str:
    return " ".join(spoken_tokens(text.replace("ё", "е")))


def said_in_one_turn(value: str, turns: list[str]) -> bool:
    wanted = comparable(value)
    if not wanted:
        return False
    return any(f" {wanted} " in f" {comparable(turn)} " for turn in turns)


def spoken_digits(text: str) -> str:
    return "".join(ch for ch in comparable(text) if ch.isdigit())


def national_digits(value: str) -> str:
    digits = spoken_digits(value)
    for prefix, length in CALLBACK_NUMBER_SHAPES:
        if digits.startswith(prefix) and len(digits) == length:
            return digits[len(prefix) :]
    return ""


def digits_the_caller_said(value: str, turns: list[str]) -> bool:
    wanted = national_digits(value)
    if not wanted:
        return False
    canonical = spoken_digits(value)
    country = canonical[: -len(wanted)]
    trunk = {"7": "8", "375": "80"}[country]
    forms = {wanted, canonical, f"00{canonical}", f"{trunk}{wanted}"}
    limit = max(map(len, forms))
    for stop in range(1, len(turns) + 1):
        for start in range(stop - 1, max(-1, stop - limit - 1), -1):
            text = " ".join(turns[start:stop])
            partials: set[str] = set()
            corrections: set[tuple[str, str]] = set()
            previous = ""
            for numeric, tokens in groupby(spoken_tokens(text.replace("ё", "е")), str.isdecimal):
                if not numeric:
                    continue
                digits = "".join(tokens)
                if (previous, digits) in corrections:
                    return True
                partials = {part + digits for part in partials | {""} if len(part) + len(digits) <= limit}
                if partials & forms:
                    return True
                for part in partials:
                    for form in forms:
                        if len(part) != len(form):
                            continue
                        for size in range(1, len(wanted)):
                            if part[:-size] == form[:-size]:
                                corrections.add((part[-size:], form[-size:]))
                previous = digits
    return False
