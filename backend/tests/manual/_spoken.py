import re

NUMBER_WORDS = {
    "один": 1,
    "одна": 1,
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
    "двенадцать": 12,
    "пятнадцать": 15,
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
HALF_THOUSAND_WORDS = ("полторы", "полутора")
UNICODE_SPACES = str.maketrans({"\u202f": " ", "\u00a0": " ", "\u2009": " ", "\u2007": " "})


def normalize_spoken(text: str) -> str:
    lowered = (text or "").translate(UNICODE_SPACES).lower()
    return re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", lowered)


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
