import re
from datetime import datetime

READBACK_FIELDS = ("phone", "phone_number", "datetime", "date", "time")
TIME_FIELDS = ("datetime", "date", "time")

READBACK_WINDOW_TURNS = 3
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


def offered_tool(tool_name: str, tool_defs: list[dict]) -> str | None:
    return tool_name if tool_name and tool_name in {tool.get("name") for tool in tool_defs} else None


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

HUNDREDS = {
    "сто": 100,
    "двести": 200,
    "триста": 300,
    "четыреста": 400,
    "пятьсот": 500,
    "шестьсот": 600,
    "семьсот": 700,
    "восемьсот": 800,
    "девятьсот": 900,
}


def normalize_spoken(text: str) -> str:
    return "".join(spoken_tokens(text))


def spoken_tokens(text: str) -> list[str]:
    words = [w for w in re.split(r"[^\w]+", text.lower()) if w]
    out: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in HUNDREDS:
            value, taken = _hundreds_run(words, i)
            out.append(str(value))
            i += taken
            continue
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
    return out


def _hundreds_run(words: list[str], start: int) -> tuple[int, int]:
    value = HUNDREDS[words[start]]
    taken = 1
    nxt = words[start + 1] if start + 1 < len(words) else ""
    if nxt in TEENS:
        return value + TEENS[nxt], taken + 1
    if nxt in TENS:
        value += TENS[nxt]
        taken += 1
        after = words[start + 2] if start + 2 < len(words) else ""
        if after in UNITS and UNITS[after] != 0:
            return value + UNITS[after], taken + 1
        return value, taken
    if nxt in UNITS and UNITS[nxt] != 0:
        return value + UNITS[nxt], taken + 1
    return value, taken


def national_digits(value: str) -> str:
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
        return True
    if name in TIME_FIELDS:
        spoken_numbers = re.findall(r"\d+", spoken) + re.findall(r"\d+", normalize_spoken(spoken))
        hour = int(wanted)
        return any(str(hour) == n or (hour >= 13 and str(hour - 12) == n) for n in spoken_numbers)
    return wanted in digits_of(normalize_spoken(spoken))


def missing_readbacks(arguments: dict, spoken: str) -> list[str]:
    return [
        name
        for name in READBACK_FIELDS
        if (raw := arguments.get(name)) is not None and not value_was_read_back(name, raw, spoken)
    ]
