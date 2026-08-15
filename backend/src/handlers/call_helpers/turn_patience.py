import re

RU_UNFINISHED_PREPOSITIONS = frozenset(
    [
        "на",
        "в",
        "во",
        "за",
        "к",
        "ко",
        "с",
        "со",
        "по",
        "у",
        "о",
        "об",
        "обо",
        "от",
        "до",
        "из",
        "изо",
        "без",
        "для",
        "при",
        "про",
        "через",
        "над",
        "под",
        "подо",
        "перед",
        "между",
        "около",
        "кроме",
        "насчёт",
        "вместо",
        "ради",
    ]
)
RU_UNFINISHED_CONJUNCTIONS = frozenset(
    ["и", "а", "но", "или", "либо", "что", "чтобы", "чтоб", "если", "хотя", "будто", "словно", "причём", "зато"]
)
RU_HESITATION_FILLERS = frozenset(["э", "ээ", "эээ", "эм", "эмм", "гм", "хм", "м", "мм", "ммм", "ну", "значит", "типа"])
RU_UNFINISHED_TAIL_BIGRAMS = frozenset({("то", "есть"), ("это", "самое"), ("как", "его")})
RU_UNFINISHED_TAIL_WORDS = RU_UNFINISHED_PREPOSITIONS | RU_UNFINISHED_CONJUNCTIONS | RU_HESITATION_FILLERS

RU_SPELLED_LETTER_NAMES = frozenset(
    [
        "а",
        "бэ",
        "вэ",
        "гэ",
        "дэ",
        "е",
        "ё",
        "жэ",
        "зэ",
        "и",
        "й",
        "ка",
        "эль",
        "эм",
        "эн",
        "о",
        "пэ",
        "эр",
        "эс",
        "тэ",
        "у",
        "эф",
        "ха",
        "це",
        "че",
        "ша",
        "ща",
        "твёрдый",
        "ы",
        "мягкий",
        "э",
        "ю",
        "я",
    ]
)

TOKEN_PATTERN = re.compile(r"[а-яёa-z]+")


def unfinished_caller_turn(text: str) -> bool:
    tokens = TOKEN_PATTERN.findall(text.lower())
    if not tokens:
        return False
    if len(tokens) == 1 and tokens[0] not in RU_HESITATION_FILLERS:
        return False
    if tuple(tokens[-2:]) in RU_UNFINISHED_TAIL_BIGRAMS:
        return True
    if len(tokens) >= 2 and tokens[-1] in RU_SPELLED_LETTER_NAMES and tokens[-2] in RU_SPELLED_LETTER_NAMES:
        return False
    return tokens[-1] in RU_UNFINISHED_TAIL_WORDS
