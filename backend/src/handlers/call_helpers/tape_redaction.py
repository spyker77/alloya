import hashlib
import hmac
import re

import orjson

from src.handlers.call_helpers.readback import CONFIRMATION_WORDS, HOUR_LEAD_WORDS, HOUR_TAIL_WORDS
from src.handlers.call_helpers.turn_patience import (
    RU_BARE_SUBJECTS,
    RU_OPEN_COMPLEMENT_VERBS,
    RU_SUBJECT_VERB_BIGRAMS,
    RU_UNFINISHED_TAIL_BIGRAMS,
    RU_UNFINISHED_TAIL_WORDS,
)

WORD_RE = re.compile(r"\w+")
REDACTED_TEXT_KEYS = frozenset({"raw", "delta", "text", "transcript", "instructions", "words", "message"})
JSON_TEXT_KEYS = frozenset({"arguments"})
CONVERSATION_WORDS = frozenset(
    {
        "да",
        "нет",
        "ага",
        "угу",
        "алло",
        "ну",
        "хорошо",
        "ладно",
        "спасибо",
        "пожалуйста",
        "до",
        "свидания",
        "здравствуйте",
        "привет",
        "повторите",
        "извините",
    }
)
PRESERVED_WORDS = (
    CONVERSATION_WORDS
    | RU_UNFINISHED_TAIL_WORDS
    | RU_OPEN_COMPLEMENT_VERBS
    | RU_BARE_SUBJECTS
    | CONFIRMATION_WORDS
    | HOUR_LEAD_WORDS
    | HOUR_TAIL_WORDS
    | {word for bigram in RU_UNFINISHED_TAIL_BIGRAMS | RU_SUBJECT_VERB_BIGRAMS for word in bigram}
)
CYRILLIC_LOWER = "абвгдежзийклмнопрстуфхцчшщъыьэюя"
LATIN_LOWER = "abcdefghijklmnopqrstuvwxyz"
DIGITS = "0123456789"


def normalized(word: str) -> str:
    return word.casefold().replace("ё", "е")


def pseudo_word(word: str, salt: bytes) -> str:
    stream = hmac.new(salt, normalized(word).encode(), hashlib.sha256).digest() * (len(word) // 32 + 1)
    letters = []
    for index, char in enumerate(word):
        lower = char.casefold()
        if lower.isdigit():
            alphabet = DIGITS
        elif "а" <= lower <= "я" or lower == "ё":
            alphabet = CYRILLIC_LOWER
        elif "a" <= lower <= "z":
            alphabet = LATIN_LOWER
        else:
            letters.append(char)
            continue
        picked = alphabet[stream[index] % len(alphabet)]
        letters.append(picked.upper() if char.isupper() else picked)
    return "".join(letters)


def redacted_text(text: str, salt: bytes) -> str:
    def replace(match: re.Match[str]) -> str:
        word = match.group(0)
        if len(word) == 1 or normalized(word) in PRESERVED_WORDS:
            return word
        return pseudo_word(word, salt)

    return WORD_RE.sub(replace, text)


def redacted_json_text(text: str, salt: bytes) -> str:
    try:
        parsed = orjson.loads(text)
    except orjson.JSONDecodeError:
        return redacted_text(text, salt)
    return orjson.dumps(redacted_values(parsed, salt)).decode()


def redacted_values(node: object, salt: bytes) -> object:
    if isinstance(node, dict):
        return {key: redacted_values(value, salt) for key, value in node.items()}
    if isinstance(node, list):
        return [redacted_values(value, salt) for value in node]
    if isinstance(node, str):
        return redacted_text(node, salt)
    return node


def redacted_node(node: object, key: str | None, salt: bytes) -> object:
    if isinstance(node, dict):
        return {name: redacted_node(value, name, salt) for name, value in node.items()}
    if isinstance(node, list):
        return [redacted_node(value, key, salt) for value in node]
    if isinstance(node, str) and key in JSON_TEXT_KEYS:
        return redacted_json_text(node, salt)
    if isinstance(node, str) and key in REDACTED_TEXT_KEYS:
        return redacted_text(node, salt)
    return node


def redacted_tape(entries: list[dict], salt: bytes) -> list[dict]:
    return [redacted_node(entry, None, salt) for entry in entries]


def spoken_words(entries: list[dict]) -> set[str]:
    words: set[str] = set()

    def collect(node: object, key: str | None) -> None:
        if isinstance(node, dict):
            for name, value in node.items():
                collect(value, name)
        elif isinstance(node, list):
            for value in node:
                collect(value, key)
        elif isinstance(node, str) and key in REDACTED_TEXT_KEYS | JSON_TEXT_KEYS:
            words.update(
                word for word in WORD_RE.findall(node) if len(word) > 1 and normalized(word) not in PRESERVED_WORDS
            )

    for entry in entries:
        collect(entry, None)
    return words
