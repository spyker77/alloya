import pytest
from yandex_ai_studio_sdk._speechkit.speech_to_text.result.event import (
    SpeechToTextStreamingEventType,
)

from src.config import CONFIG
from src.infrastructure.speechkit import STT_SERVICE_NAME, get_ai_studio
from src.infrastructure.transcription import STT_LANGUAGE, YandexTranscriptionStream, get_speech_transcriber, word_text

SAMPLE_RATE = 8000
FRAME = b"\x00" * 640


class StubBistream:
    def __init__(self, events: list) -> None:
        self.events = events
        self.written: list[bytes] = []
        self.finished = False

    async def write(self, pcm16: bytes) -> None:
        self.written.append(pcm16)

    async def done_writing(self) -> None:
        self.finished = True

    async def __aiter__(self):
        for event in self.events:
            yield event


class Word:
    def __init__(self, text: str) -> None:
        self.text = text


class Alternative:
    def __init__(self, spoken: str, refined: str | None = None) -> None:
        self.words = [Word(part) for part in spoken.split()]
        self.text = refined if refined is not None else spoken


class Alternatives:
    def __init__(self, spoken: str, refined: str | None = None) -> None:
        self.alternatives = [Alternative(spoken, refined)] if spoken else []


def event(kind: str, text: str):
    return SimpleEvent(SpeechToTextStreamingEventType(kind), Alternatives(text))


class SimpleEvent:
    def __init__(self, event_type, payload) -> None:
        self.event_type = event_type
        self.partial = payload if event_type is SpeechToTextStreamingEventType.partial else None
        self.final = payload if event_type is SpeechToTextStreamingEventType.final else None
        self.status_code = payload if event_type is SpeechToTextStreamingEventType.status_code else None


def stub_speechkit(monkeypatch, asked: dict, events: list | None = None) -> None:
    class Speechkit:
        AudioFormat = get_ai_studio().speechkit.AudioFormat

        def speech_to_text(self, **kwargs):
            asked.update(kwargs)
            return type("Handle", (), {"create_bistream": staticmethod(lambda timeout: StubBistream(events or []))})()

    monkeypatch.setattr(
        "src.infrastructure.transcription.get_ai_studio",
        lambda: type("Studio", (), {"speechkit": Speechkit()})(),
    )


async def collect(stream: YandexTranscriptionStream) -> list:
    return [update async for update in stream]


async def test_partials_and_finals_are_mapped_with_their_finality():
    stream = YandexTranscriptionStream(StubBistream([event("partial", "слушаю"), event("final", "слушаю вас")]))

    updates = await collect(stream)

    assert [(u.text, u.is_final) for u in updates] == [("слушаю", False), ("слушаю вас", True)]


async def test_a_revising_partial_is_passed_through_unchanged():
    stream = YandexTranscriptionStream(StubBistream([event("partial", "на день"), event("final", "на девять утра")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["на день", "на девять утра"]
    assert not updates[-1].text.startswith(updates[0].text)


async def test_non_transcript_events_are_ignored():
    keep_alive = SimpleEvent(SpeechToTextStreamingEventType.status_code, Alternatives("не реплика"))
    stream = YandexTranscriptionStream(StubBistream([keep_alive, event("final", "готово")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["готово"]


async def test_empty_transcripts_never_reach_the_handler():
    stream = YandexTranscriptionStream(StubBistream([event("partial", ""), event("final", "есть")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["есть"]


async def test_audio_reaches_the_stream_and_finish_closes_the_write_side():
    stub = StubBistream([])
    stream = YandexTranscriptionStream(stub)

    await stream.send(FRAME)
    await stream.finish()

    assert stub.written == [FRAME]
    assert stub.finished


def test_word_tokens_are_used_rather_than_the_refinement():
    assert word_text(Alternatives("в девять утра", refined="В 9 утра")) == "в девять утра"


def test_an_empty_alternative_yields_no_text():
    assert word_text(Alternatives("")) == ""
    assert word_text(None) == ""


def test_the_configured_stt_endpoint_reaches_the_shared_client(monkeypatch):
    monkeypatch.setattr(CONFIG, "SPEECHKIT_STT_ENDPOINT", "fake-speechkit:9103")
    get_ai_studio.cache_clear()

    assert get_ai_studio()._client._service_map_override[STT_SERVICE_NAME] == "fake-speechkit:9103"


@pytest.mark.parametrize("rate", [8000, 24000])
def test_the_stream_is_opened_as_russian_mono_pcm_at_the_given_rate(monkeypatch, rate):
    asked: dict = {}
    stub_speechkit(monkeypatch, asked)

    get_speech_transcriber().open(rate)

    assert asked["language_codes"] == [STT_LANGUAGE]
    assert asked["audio_format"].sample_rate_hertz == rate
    assert asked["audio_format"].channels == 1
