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
    stream = iter(spoken_digits(" ".join(turns)))
    return all(digit in stream for digit in wanted)
