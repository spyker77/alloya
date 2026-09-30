import re

from src.enums.telephony import CallDirectionEnum

EXTENSION_SPLIT = re.compile(r"(?:доб|ext|#|,|;)", re.IGNORECASE)


def normalize_to_e164(raw: str) -> str:
    if not raw:
        return raw
    head = EXTENSION_SPLIT.split(raw, maxsplit=1)[0]
    had_plus = head.lstrip().startswith("+")
    digits = re.sub(r"\D", "", head)
    if not digits:
        return raw
    if not had_plus:
        if digits.startswith("00"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("80"):
            digits = "375" + digits[2:]
        elif len(digits) == 11 and digits[0] == "8":
            digits = "7" + digits[1:]
        elif len(digits) == 10:
            digits = "7" + digits
    return f"+{digits}"


CALLBACK_NUMBER_SHAPES = (("7", 11), ("375", 12))


def dictated_form(dictated: str | None, number: str) -> str:
    if dictated and normalize_to_e164(dictated) == number:
        return dictated
    return number


def extracted_callback_number(spoken: str | None) -> str | None:
    if not spoken:
        return None
    normalized = normalize_to_e164(spoken)
    if not normalized.startswith("+"):
        return None
    digits = normalized[1:]
    if not digits.isdigit():
        return None
    if not any(digits.startswith(prefix) and len(digits) == length for prefix, length in CALLBACK_NUMBER_SHAPES):
        return None
    return normalized


def counterparty_number(direction: CallDirectionEnum, called_number: str, outgoing_number: str) -> str:
    return outgoing_number if direction == CallDirectionEnum.INCOMING else called_number
