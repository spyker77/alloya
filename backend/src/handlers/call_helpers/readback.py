import re
from datetime import datetime

# Only values a caller can hear mis-transcribed and only ones we can verify was SPOKEN. Free text is
# excluded on purpose: nobody reads a comment back verbatim, so requiring it would refuse valid writes.
READBACK_FIELDS = ("phone", "phone_number", "datetime", "date", "time")
TIME_FIELDS = ("datetime", "date", "time")

# How far back a read-back still counts. The confirmation normally sits in the turn right before the write;
# a wider window would let a number spoken early in the call excuse a value captured much later.
READBACK_WINDOW_TURNS = 3
# The gate nudges, it does not veto. Refusing forever turns an imperfect measurement into a stuck call.
MAX_READBACK_REFUSALS = 1

READBACK_REQUIRED_MESSAGE = (
    "Прежде чем оформлять, повтори собеседнику вслух то, что записал, и дождись подтверждения. "
    "После подтверждения вызови инструмент снова."
)

READBACK_FIELD_LABELS = {
    "phone": "телефон",
    "phone_number": "телефон",
    "datetime": "дату и время",
    "date": "дату",
    "time": "время",
}


def readback_whisper(tool_name: str, arguments: dict, missing: list[str]) -> str:
    values = "; ".join(f"{READBACK_FIELD_LABELS[name]}: {arguments.get(name)}" for name in missing)
    return (
        f"Действие пока НЕ выполнено. Сначала произнеси собеседнику вслух своими словами ({values}) "
        f"и спроси, всё ли верно. Как только собеседник подтвердит — сразу СНОВА вызови инструмент "
        f"{tool_name} с теми же данными."
    )


def digits_of(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


UNITS = {
    "ноль": 0,
    "один": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
}
TEENS = {
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
}
TENS = {
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
}


def normalize_spoken(text: str) -> str:
    # A read-back is SPEECH: «девять шесть два» is «962». Russian compounds have to FOLD — «двадцать два» is
    # 22, not 20 then 2 — or every correctly-read-back number with a compound group would be refused.
    words = [w for w in re.split(r"[^\w]+", text.lower()) if w]
    out: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in TENS and i + 1 < len(words) and words[i + 1] in UNITS and UNITS[words[i + 1]] != 0:
            out.append(str(TENS[word] + UNITS[words[i + 1]]))
            i += 2
            continue
        for table in (TEENS, TENS, UNITS):
            if word in table:
                out.append(str(table[word]))
                break
        else:
            out.append(word)
        i += 1
    return "".join(out)


def national_digits(value: str) -> str:
    # A caller dictates ten digits; we store E.164 with +7. Comparing raw would refuse every correct
    # read-back of a Russian phone number, so drop the country/trunk prefix before matching.
    digits = digits_of(value)
    if len(digits) == 11 and digits[0] in ("7", "8"):
        return digits[1:]
    return digits


def readback_target(name: str, value: str) -> str:
    if name in TIME_FIELDS:
        try:
            return str(datetime.fromisoformat(str(value)).hour)
        except ValueError:
            return ""
    return national_digits(str(value))


def value_was_read_back(name: str, value: str, spoken: str) -> bool:
    wanted = readback_target(name, value)
    if not wanted:
        return True  # nothing verifiable to compare — the gate has no opinion
    if name in TIME_FIELDS:
        # Whole numbers, so 1 does not match inside 11 — and read from BOTH forms, because normalising
        # numerals also strips the colon that keeps «11:00» from reading as 1100.
        spoken_numbers = re.findall(r"\d+", spoken) + re.findall(r"\d+", normalize_spoken(spoken))
        return wanted in spoken_numbers
    return wanted in digits_of(normalize_spoken(spoken))


def missing_readbacks(arguments: dict, spoken: str) -> list[str]:
    return [
        name
        for name in READBACK_FIELDS
        if (raw := arguments.get(name)) is not None and not value_was_read_back(name, raw, spoken)
    ]
