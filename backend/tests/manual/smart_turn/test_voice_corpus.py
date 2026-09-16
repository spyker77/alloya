import httpx
import pytest
from tests.manual.smart_turn import voice_corpus


def test_clip_names_carry_no_dash_so_the_holdout_split_keeps_a_recording_together():
    assert voice_corpus.clip_name(7, "Kore") == "007kore.wav"
    assert "-" not in voice_corpus.clip_name(23, "coral")


def test_speech_request_asks_for_wav_with_the_caller_note():
    request = voice_corpus.speech_request("gpt-4o-mini-tts", "coral", "Здравствуйте")

    assert request["response_format"] == "wav"
    assert request["instructions"] == voice_corpus.NOTE
    assert request["voice"] == "coral"


def test_quota_waits_retry_only_on_too_many_requests(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(voice_corpus.time, "sleep", waits.append)
    request = httpx.Request("POST", voice_corpus.OPENAI_SPEECH_URL)
    outcomes = iter(
        [
            httpx.HTTPStatusError("quota", request=request, response=httpx.Response(429, request=request)),
            httpx.HTTPStatusError("quota", request=request, response=httpx.Response(429, request=request)),
            b"wav",
        ]
    )

    def attempt() -> bytes:
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert voice_corpus.with_quota_waits(attempt, voice_corpus.openai_status, 20.0) == b"wav"
    assert waits == [20.0, 20.0]


def test_quota_waits_raise_other_errors_at_once(monkeypatch):
    monkeypatch.setattr(voice_corpus.time, "sleep", lambda _: pytest.fail("no wait for a non-quota error"))
    request = httpx.Request("POST", voice_corpus.OPENAI_SPEECH_URL)

    def attempt() -> bytes:
        raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(400, request=request))

    with pytest.raises(httpx.HTTPStatusError):
        voice_corpus.with_quota_waits(attempt, voice_corpus.openai_status, 20.0)


def test_gemini_status_reads_the_sdk_error_code():
    class QuotaError(Exception):
        code = 429

    assert voice_corpus.gemini_status(QuotaError()) == 429
    assert voice_corpus.gemini_status(RuntimeError()) is None


def test_pcm_source_args_follow_the_mime_rate():
    assert voice_corpus.pcm_source_args("audio/l16; rate=24000; channels=1") == [
        "-f",
        "s16le",
        "-ar",
        "24000",
        "-ac",
        "1",
    ]
