import re

import pytest

from src.ai import prompt_assembler
from src.enums.assistant import (
    VOICE_GENDERS,
    OpenAIVoiceEnum,
    VoiceGenderEnum,
    YandexVoiceEnum,
    voice_gender,
)
from src.enums.telephony import CallDirectionEnum
from src.handlers.call_helpers import control_plane, lines, response_output, session
from src.handlers.call_helpers.lines import SPOKEN_LINES, SpokenLineEnum, spoken_line

SPEECH_MODULES = (lines, control_plane, response_output, session, prompt_assembler)
GENDERED_FORMS = (
    ("поняла", "понял"),
    ("узнала", "узнал"),
    ("нашла", "нашёл"),
    ("услышала", "услышал"),
    ("расслышала", "расслышал"),
    ("сказала", "сказал"),
    ("смогла", "смог"),
    ("записала", "записал"),
    ("проверила", "проверил"),
    ("уточнила", "уточнил"),
    ("оформила", "оформил"),
    ("перезвонила", "перезвонил"),
    ("позвонила", "позвонил"),
    ("готова", "готов"),
    ("отменила", "отменил"),
    ("рада", "рад"),
    ("свободна", "свободен"),
    ("согласна", "согласен"),
    ("сама", "сам"),
    ("собралась", "собрался"),
    ("убрала", "убрал"),
    ("подключена", "подключён"),
)
REGEX_SOURCE_PATTERN = re.compile(r"\\s\+|\(\?:|\\w\*")
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?…])\s+|\n+")
THIRD_PARTY_PHRASES = (
    "не проговаривай сам вызов",
    "если собеседник сам прямо попросит",
    "если собеседник сам диктует",
    "сам звонок запланирует система",
    "собеседник не понял или не расслышал",
    "если он даёт понять, что не понял",
    "«не расслышал»",
    "собеседник уже услышал",
    "собеседник услышал только начало",
    "«сам оформлю»",
    "«я сама позвоню»",
    "система сама",
    "система исключает его сама",
    "сам факт",
)


def outside_third_party_quotes(text: str, start: int, end: int) -> bool:
    lowered = text.lower()
    for phrase in THIRD_PARTY_PHRASES:
        position = lowered.find(phrase)
        while position != -1:
            if position <= start and end <= position + len(phrase):
                return False
            position = lowered.find(phrase, position + 1)
    return True


def marked_forms(text: str) -> set[str]:
    known = {form for pair in GENDERED_FORMS for form in pair}
    if REGEX_SOURCE_PATTERN.search(text):
        return set()
    found: set[str] = set()
    for match in re.finditer(r"[а-яёА-ЯЁ]+", text):
        word = match.group().lower()
        if word not in known or not outside_third_party_quotes(text, match.start(), match.end()):
            continue
        if text[match.end() : match.end() + 3] == "(а)":
            found.update({word, f"{word}а"})
            continue
        found.add(word)
    return found


def gendered_speaker_forms(text: str) -> set[str]:
    return marked_forms(text)


def names_both_genders(text: str) -> bool:
    forms = marked_forms(text)
    return any(feminine in forms and masculine in forms for feminine, masculine in GENDERED_FORMS)


def one_gender_sentences(text: str) -> list[str]:
    return [
        sentence
        for sentence in SENTENCE_BOUNDARY.split(text)
        if gendered_speaker_forms(sentence) and not names_both_genders(sentence)
    ]


def registered_variants() -> set[str]:
    return {
        text
        for by_direction in SPOKEN_LINES.values()
        for by_gender in by_direction.values()
        for text in by_gender.values()
    }


def russian_constants(module) -> list[tuple[str, str]]:
    return [
        (name, value)
        for name, value in vars(module).items()
        if name.isupper() and isinstance(value, str) and re.search("[а-яё]", value, re.IGNORECASE)
    ]


def test_every_voice_the_product_offers_has_a_declared_gender():
    unmapped = [voice for voice in (*YandexVoiceEnum, *OpenAIVoiceEnum) if voice not in VOICE_GENDERS]
    assert unmapped == []


@pytest.mark.parametrize("kind", sorted(SpokenLineEnum))
@pytest.mark.parametrize("direction", sorted(CallDirectionEnum))
@pytest.mark.parametrize("voice", sorted(YandexVoiceEnum))
def test_every_system_line_resolves_for_every_direction_and_voice(kind, direction, voice):
    assert spoken_line(kind, direction, voice).strip()


@pytest.mark.parametrize("kind", sorted(SpokenLineEnum))
@pytest.mark.parametrize("direction", sorted(CallDirectionEnum))
def test_a_masculine_voice_never_hears_a_feminine_system_line(kind, direction):
    masculine = spoken_line(kind, direction, YandexVoiceEnum.SERGEY)
    feminine_only = {form for form in gendered_speaker_forms(masculine) if form in {pair[0] for pair in GENDERED_FORMS}}
    assert feminine_only == set()


@pytest.mark.parametrize("module", SPEECH_MODULES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
def test_no_spoken_or_instruction_constant_assumes_one_gender(module):
    variants = registered_variants()
    offenders = [
        f"{module.__name__}.{name}: {sorted(gendered_speaker_forms(sentence))} in {sentence.strip()[:60]!r}"
        for name, value in russian_constants(module)
        if value not in variants and value not in prompt_assembler.PERSONA_RULES.values()
        for sentence in one_gender_sentences(value)
    ]
    assert offenders == []


def test_the_persona_rule_covers_every_gender_and_never_falls_back_silently():
    assert set(prompt_assembler.PERSONA_RULES) == set(VoiceGenderEnum)
    assert prompt_assembler._build_persona_rule("a-voice-we-have-never-shipped").strip()
    assert voice_gender(YandexVoiceEnum.SERGEY) is VoiceGenderEnum.MASCULINE


@pytest.mark.parametrize(
    ("feminine", "masculine"),
    [
        ("в базе я не нашла таких данных", "в базе я не нашёл таких данных"),
        ("я не совсем поняла вопрос", "я не совсем понял вопрос"),
    ],
)
def test_the_knowledge_denial_guard_reads_both_genders(feminine, masculine):
    detects = (prompt_assembler.KB_FACT_DENIAL_PATTERN, prompt_assembler.KB_CLARIFICATION_PATTERN)
    assert any(pattern.search(feminine) for pattern in detects)
    assert any(pattern.search(masculine) for pattern in detects)
