from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from src.enums.telephony import SpeakerEnum
from src.infrastructure.speechkit import SpeechWord
from tests.e2e import _kb_probe
from tests.e2e._kb_probe import GROUNDED, HEARD_STEMS, QUESTION, hits, matched_calls
from tests.e2e.audio import SAMPLE_RATE


def test_price_evidence_accepts_spoken_amounts_but_not_numeric_substrings():
    for text in (
        "Стоимость 1500 рублей",
        "Стоимость 1 500 рублей",
        "Стоимость тысяча пятьсот рублей",
        "Стоимость тысячу пятьсот рублей",
        "Стоимость полторы тысячи",
    ):
        assert hits([text], GROUNDED) == 1, text
    for text in ("Цена 15000 рублей", "Цена пятнадцать тысяч пятьсот рублей", "Цена 1500.5 рублей", "Нет цены"):
        assert hits([text], GROUNDED) == 0, text
    assert hits(["Сколько стоит?"], HEARD_STEMS) == 1


def test_concurrency_outcomes_cannot_count_duplicates_or_the_wrong_speaker():
    first, second, third = uuid4(), uuid4(), uuid4()
    rows = [
        (first, SpeakerEnum.CALLER, QUESTION),
        (first, SpeakerEnum.ASSISTANT, "Цена 1500 рублей"),
        (first, SpeakerEnum.ASSISTANT, "Повторяю, 1500 рублей"),
        (first, SpeakerEnum.ASSISTANT, "Итого 1500 рублей"),
        (second, SpeakerEnum.ASSISTANT, QUESTION),
        (second, SpeakerEnum.CALLER, "Цена 1500 рублей?"),
        (third, SpeakerEnum.CALLER, QUESTION),
    ]
    heard = matched_calls(rows, SpeakerEnum.CALLER, HEARD_STEMS)
    answered = matched_calls(rows, SpeakerEnum.ASSISTANT, GROUNDED)
    assert heard == {first, third}
    assert answered == {first}
    assert heard & answered == {first}


async def test_grounding_uses_received_audio_after_the_question_and_waits_for_playout(monkeypatch):
    settled = AsyncMock()
    line = SimpleNamespace(heard_pcm=[(99.0, b"old"), (100.0, b"first"), (100.1, b"last")])

    async def transcribe(pcm, rate, usage):
        settled.assert_awaited_once_with(line, 100.0)
        assert pcm == b"firstlast" and rate == SAMPLE_RATE
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield (SpeechWord("тысяча", 0, 500),)
        yield (SpeechWord("пятьсот", 500, 1000),)
        usage.completed = True

    monkeypatch.setattr(_kb_probe, "line_settled", settled)
    monkeypatch.setattr(_kb_probe, "transcribe_clip", transcribe)
    assert await _kb_probe.heard_answer(line, 100.0) == "тысяча пятьсот"
