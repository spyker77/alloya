import re
from decimal import Decimal

NUMBER_WORDS = {
    "ноль": 0,
    "один": 1,
    "одна": 1,
    "одно": 1,
    "одну": 1,
    "два": 2,
    "две": 2,
    "двух": 2,
    "три": 3,
    "трёх": 3,
    "трех": 3,
    "трем": 3,
    "четыре": 4,
    "четырёх": 4,
    "четырех": 4,
    "пять": 5,
    "пяти": 5,
    "шесть": 6,
    "шести": 6,
    "семь": 7,
    "семи": 7,
    "восемь": 8,
    "восьми": 8,
    "девять": 9,
    "девяти": 9,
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
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
    "сто": 100,
    "ста": 100,
    "двести": 200,
    "двухсот": 200,
    "триста": 300,
    "трёхсот": 300,
    "трехсот": 300,
    "четыреста": 400,
    "четырёхсот": 400,
    "четырехсот": 400,
    "пятьсот": 500,
    "пятисот": 500,
    "шестьсот": 600,
    "шестисот": 600,
    "семьсот": 700,
    "семисот": 700,
    "восемьсот": 800,
    "восьмисот": 800,
    "девятьсот": 900,
    "девятисот": 900,
}
THOUSAND_WORDS = ("тысяч", "тысячи", "тысяча", "тысячу", "тыс")
TRANSCRIPT_NUMBER_WORDS = {
    word: NUMBER_WORDS[word]
    for word in [
        "ноль",
        "один",
        "одна",
        "одно",
        "два",
        "две",
        "три",
        "четыре",
        "пять",
        "шесть",
        "семь",
        "восемь",
        "девять",
        "десять",
        "одиннадцать",
        "двенадцать",
        "тринадцать",
        "четырнадцать",
        "пятнадцать",
        "шестнадцать",
        "семнадцать",
        "восемнадцать",
        "девятнадцать",
        "двадцать",
        "тридцать",
        "сорок",
        "пятьдесят",
        "шестьдесят",
        "семьдесят",
        "восемьдесят",
        "девяносто",
        "сто",
        "двести",
        "триста",
        "четыреста",
        "пятьсот",
        "шестьсот",
        "семьсот",
        "восемьсот",
        "девятьсот",
    ]
}
HALF_THOUSAND_WORDS = ("полторы", "полутора")
UNICODE_SPACES = str.maketrans({"\u202f": " ", "\u00a0": " ", "\u2009": " ", "\u2007": " "})
SPOKEN_NUMBER_TOKEN = "(?:" + "|".join((*NUMBER_WORDS, *THOUSAND_WORDS, *HALF_THOUSAND_WORDS, r"\d+(?:[.,]\d+)?")) + ")"
RUBLE_NUMBER_TOKEN = SPOKEN_NUMBER_TOKEN + r"(?=\s|руб(?:лей|ля|ль)?\b|₽|$)"
RUBLE_AMOUNT_PATTERN = re.compile(
    rf"(?<![\w.,])({RUBLE_NUMBER_TOKEN}(?:\s+{RUBLE_NUMBER_TOKEN})*)\s*(?:руб(?:лей|ля|ль)?(?!\w)|₽)"
)
SPOKEN_AMOUNT_PATTERN = re.compile(rf"(?<![\w.,]){SPOKEN_NUMBER_TOKEN}(?:\s+{SPOKEN_NUMBER_TOKEN})*(?!\w)")
NORMALIZED_RUBLE_PATTERN = re.compile(r"(?<![\w.,])(\d+(?:\.\d+)?) рублей\b")
HALF_NUMBER_PATTERN = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r"|\d+)\s+с\s+половиной\b")


def normalize_spoken(text: str) -> str:
    lowered = (text or "").translate(UNICODE_SPACES).lower()
    return re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", lowered)


def normalize_numeric_speech(text: str) -> str:
    return HALF_NUMBER_PATTERN.sub(
        lambda match: str(Decimal(str(NUMBER_WORDS.get(match[1], match[1]))) + Decimal("0.5")),
        normalize_spoken(text),
    )


def normalize_ruble_amounts(text: str) -> str:
    text = re.sub(r"(?<=\d)(?=[а-яё])|(?<=[а-яё])(?=\d)", " ", normalize_numeric_speech(text))
    text = re.sub(r"\bтыс\.(?=\s|руб|$)", "тыс ", text)

    def replace_amount(match: re.Match) -> str:
        total = Decimal(0)
        pending = None
        for index, word in enumerate(match[1].split()):
            if word in THOUSAND_WORDS:
                total += (Decimal(1) if pending is None else pending) * 1000
                pending = None
            else:
                value = Decimal(
                    "1.5" if word in HALF_THOUSAND_WORDS else str(NUMBER_WORDS.get(word, word)).replace(",", ".")
                )
                if index == 1 and pending is not None and pending in range(1, 10) and 100 <= value < 1000:
                    total = pending * 1000
                    pending = value
                else:
                    pending = (Decimal(0) if pending is None else pending) + value
        value = total + (Decimal(0) if pending is None else pending)
        amount = str(int(value)) if value == int(value) else format(value, "f")
        return f" {amount} рублей "

    return RUBLE_AMOUNT_PATTERN.sub(replace_amount, text)


def spoken_amounts(text: str) -> set[Decimal]:
    amounts = set()
    for match in SPOKEN_AMOUNT_PATTERN.finditer(normalize_numeric_speech(text)):
        words = []
        previous = None
        for word in match[0].split():
            if word in THOUSAND_WORDS:
                words.append(word)
                previous = None
                continue
            value = Decimal(
                "1.5" if word in HALF_THOUSAND_WORDS else str(NUMBER_WORDS.get(word, word)).replace(",", ".")
            )
            if previous is not None and not ((previous >= 100 and value < 100) or (previous >= 20 and value < 10)):
                amounts.add(Decimal(normalize_ruble_amounts(f"{' '.join(words)} рублей").split()[0]))
                words.clear()
            words.append(word)
            previous = value
        if words:
            amounts.add(Decimal(normalize_ruble_amounts(f"{' '.join(words)} рублей").split()[0]))
    return amounts


def spoken_values(text: str) -> set[int]:
    words = re.findall(r"[а-яёa-z0-9]+", normalize_spoken(text))
    values: set[int] = set()
    pending = 0
    carry = 0
    for word in words:
        if word.isdigit():
            number = int(word)
            values.add(number)
            if carry:
                values.add(carry + number)
            pending = number
            continue
        if word.startswith(THOUSAND_WORDS):
            base = (pending or 1) * 1000
            values.add(base)
            carry = base
            pending = 0
            continue
        if word in HALF_THOUSAND_WORDS:
            values.add(1500)
            pending = carry = 0
            continue
        if word in NUMBER_WORDS:
            number = NUMBER_WORDS[word]
            values.add(number)
            if carry:
                values.add(carry + number)
            pending = pending + number if pending and number < 100 else number
            values.add(pending)
            continue
        pending = carry = 0
    return values


def ruble_amounts(text: str) -> set[Decimal]:
    return {Decimal(value) for value in NORMALIZED_RUBLE_PATTERN.findall(normalize_ruble_amounts(text))}


def _transcript_tokens(text: str) -> list[str]:
    tokens = re.sub(r"[^\w\s]", " ", text.lower().replace("ё", "е")).split()
    out = []
    accumulated, active = 0, False
    for token in tokens:
        if token in TRANSCRIPT_NUMBER_WORDS:
            accumulated += TRANSCRIPT_NUMBER_WORDS[token]
            active = True
        elif token in ("тысяча", "тысячи", "тысяч"):
            accumulated = (accumulated or 1) * 1000
            active = True
        else:
            if active:
                out.append(str(accumulated))
                accumulated, active = 0, False
            out.append(token)
    if active:
        out.append(str(accumulated))
    return out


def word_error_rate(reference: str, hypothesis: str) -> float:
    ref, hyp = _transcript_tokens(reference), _transcript_tokens(hypothesis)
    previous = list(range(len(hyp) + 1))
    for index, word in enumerate(ref, 1):
        current = [index]
        for column, other in enumerate(hyp, 1):
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (word != other)))
        previous = current
    return previous[-1] / max(len(ref), 1)
