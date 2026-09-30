import re
from datetime import datetime

from src.enums.telephony import MessageKindEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput

READBACK_FIELDS = ("phone", "phone_number", "datetime", "date", "time")
TIME_FIELDS = ("datetime", "date", "time")

READBACK_WINDOW_TURNS = 3
MAX_READBACK_REFUSALS = 1
SPOKEN_DIGITS = ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
HOUR_LEAD_WORDS = frozenset({"в", "на", "к"})
HOUR_TAIL_WORDS = frozenset({"час", "часа", "часов", "утра", "дня", "вечера", "ночи"})
CLOCK_TIME_PATTERN = re.compile(r"(?<!\d)([01]?\d|2[0-3]):[0-5]\d(?!\d)")

SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+")
CONFIRMATION_WORDS = frozenset({"верно", "правильно", "согласны", "согласен", "согласна"})
CONFIRMATION_STEM = "подтвер"
CONFIRMATION_PHRASE = "все так"

CALLBACK_NOT_BOOKED_PREFIX = "Перезвон пока НЕ назначен."
CALLBACK_NOT_MOVED_PREFIX = "Перенос перезвона пока НЕ выполнен."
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


def callback_readback_whisper(values: dict[str, str], moving: bool) -> str:
    spoken = "; ".join(f"{READBACK_FIELD_LABELS[name]}: {value}" for name, value in values.items())
    detail = f" ({spoken})" if spoken else ""
    prefix, outcome = (
        (CALLBACK_NOT_MOVED_PREFIX, "перезвон будет перенесён")
        if moving
        else (CALLBACK_NOT_BOOKED_PREFIX, "перезвон будет назначен")
    )
    return (
        f"{prefix} Сначала произнеси собеседнику вслух своими словами, когда и куда "
        f"перезвонить{detail}, и спроси, всё ли верно. Как только собеседник подтвердит, {outcome}."
    )


def callback_confirmation_line(values: dict[str, str], moving: bool) -> str:
    number = values.get("phone")
    destination = ""
    if number:
        digits = ", ".join(SPOKEN_DIGITS[int(digit)] for digit in digits_of(number))
        prefix = "плюс " if number.startswith("+") else ""
        destination = f" на номер {prefix}{digits}"
    pending = "Перезвон ещё не перенесён." if moving else "Перезвон ещё не назначен."
    return f"{pending} Перезвонить {values['datetime']}{destination}, всё верно?"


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


def spoken_hours(text: str) -> list[int]:
    tokens = spoken_tokens(text)
    hours = [int(match.group(1)) for match in CLOCK_TIME_PATTERN.finditer(text)]
    for index, token in enumerate(tokens):
        if not token.isdigit() or int(token) > 23:
            continue
        before = tokens[index - 1] if index else ""
        after = tokens[index + 1] if index + 1 < len(tokens) else ""
        if before in HOUR_LEAD_WORDS or after in HOUR_TAIL_WORDS:
            hours.append(int(token))
    return hours


def value_was_read_back(name: str, value: str, spoken: str) -> bool:
    wanted = readback_target(name, value)
    if not wanted:
        return True
    if name in TIME_FIELDS:
        hour = int(wanted)
        return any(hour == said or (hour >= 13 and hour - 12 == said) for said in spoken_hours(spoken))
    return wanted in digits_of(normalize_spoken(spoken))


def missing_readbacks(arguments: dict, spoken: str) -> list[str]:
    return [
        name
        for name in READBACK_FIELDS
        if (raw := arguments.get(name)) is not None and not value_was_read_back(name, raw, spoken)
    ]


def retained_assistant_speech(messages: list[MessageInput]) -> str:
    said = [m for m in messages if m.speaker is SpeakerEnum.ASSISTANT and m.kind is MessageKindEnum.SPEECH]
    return " ".join(m.content for m in said[-READBACK_WINDOW_TURNS:])


def confirmation_question_words(text: str) -> list[str] | None:
    stripped = text.strip()
    if not stripped.endswith("?"):
        return None
    return re.findall(r"\w+", SENTENCE_BREAK.split(stripped)[-1].lower().replace("ё", "е"))


def ends_with_confirmation_question(text: str) -> bool:
    words = confirmation_question_words(text)
    if words is None:
        return False
    if any(word in CONFIRMATION_WORDS or word.startswith(CONFIRMATION_STEM) for word in words):
        return True
    return f" {CONFIRMATION_PHRASE} " in f" {' '.join(words)} "


def reads_back_callback_exactly(text: str, expected: str) -> bool:
    return text.strip().endswith("?") and re.findall(r"\w+", text.casefold().replace("ё", "е")) == re.findall(
        r"\w+", expected.casefold().replace("ё", "е")
    )
