import re

from src.enums.telephony import CallDirectionEnum

# Extension / trailing-note markers: their digits must NOT fold into the phone number.
EXTENSION_SPLIT = re.compile(r"(?:доб|ext|#|,|;)", re.IGNORECASE)


def normalize_to_e164(raw: str) -> str:
    # Canonicalize an RU/KZ/BY number to +<digits> so format variants of the same number compare equal. A
    # leading + is trusted (punctuation only stripped); bare national forms get trunk/country repair. Idempotent.
    if not raw:
        return raw
    head = EXTENSION_SPLIT.split(raw, maxsplit=1)[0]  # drop "…доб. 5" / "…, ext 12" before stripping
    had_plus = head.lstrip().startswith("+")
    digits = re.sub(r"\D", "", head)
    if not digits:
        return raw
    if not had_plus:
        if digits.startswith("00"):
            digits = digits[2:]  # international access prefix → already international, no national repair
        elif len(digits) == 11 and digits.startswith("80"):
            digits = "375" + digits[2:]  # Belarus national trunk (8 0XX…) — separable: RU/KZ never start 80
        elif len(digits) == 11 and digits[0] == "8":
            digits = "7" + digits[1:]  # RU/KZ national trunk 8 → country code 7
        elif len(digits) == 10:
            digits = "7" + digits  # bare RU 10-digit number missing the country code
    return f"+{digits}"


CALLBACK_NUMBER_SHAPES = (("7", 11), ("375", 12))  # the normalizer's own RU/KZ + BY scope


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
    # The other end of the call: on inbound that is the caller, on outbound the person we dialled.
    return outgoing_number if direction == CallDirectionEnum.INCOMING else called_number
