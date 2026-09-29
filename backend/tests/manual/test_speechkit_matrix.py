import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from yandex.cloud.ai.tts.v3 import tts_pb2

from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from tests.manual import _speech_chain as chain
from tests.manual import probe_speechkit_matrix as probe


@pytest.mark.parametrize("rate", [8000, 24000])
def test_progressive_timing_requires_audio_before_later_input(rate):
    events = [
        {"kind": "input", "at_s": 0.0},
        {"kind": "input", "at_s": 0.75},
        {"kind": "audio", "at_s": 1.0, "bytes": rate * 2},
        {"kind": "audio", "at_s": 1.0, "bytes": rate * 2},
    ]
    assert not probe.tts_timing(events, rate)["before_last_input"]
    events[2]["at_s"] = 0.2
    assert probe.tts_timing(events, rate)["before_last_input"]
    assert probe.tts_timing(events, rate)["underflow_s"] == 0
    events[3]["at_s"] = 1.5
    assert probe.tts_timing(events, rate)["underflow_s"] == pytest.approx(0.3)


def test_metadata_only_chunks_and_missing_audio_do_not_report_fast_speech():
    events = [{"kind": "input", "at_s": 0.0}, {"kind": "audio", "at_s": 0.1, "bytes": 0}]
    assert probe.tts_timing(events, 24000) == {
        "first_audio_s": None,
        "last_audio_s": None,
        "before_last_input": False,
        "underflow_s": None,
    }


@pytest.mark.parametrize("outcome", ["complete", "failed", "cancelled"])
async def test_probe_retains_partial_evidence_but_closes_its_rpc(monkeypatch, outcome):
    cancel = MagicMock()
    chunk = tts_pb2.UtteranceSynthesisResponse(
        audio_chunk=tts_pb2.AudioChunk(data=b"\x01\x00" * 80),
        word_timings=[tts_pb2.WordTiming(word="да", start_ms=0, length_ms=10)],
    )

    async def receive():
        yield chunk
        if outcome == "failed":
            raise RuntimeError("provider failed after audio")
        if outcome == "cancelled":
            raise asyncio.CancelledError()

    class Call:
        def __aiter__(self):
            return receive()

    call = Call()
    call.cancel = cancel
    stub = SimpleNamespace(UtteranceSynthesis=MagicMock(return_value=call))
    monkeypatch.setattr(probe, "SynthesizerStub", lambda channel: stub)
    monkeypatch.setattr(probe, "tts_channel", lambda: None)
    if outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await probe.measure_tts(probe.TtsMode.BUFFERED, "да", "lera", "neutral", 8000)
    else:
        row, audio = await probe.measure_tts(probe.TtsMode.BUFFERED, "да", "lera", "neutral", 8000)
        assert audio == chunk.audio_chunk.data
        assert row["events"][-1]["words"] == [{"word": "да", "start_ms": 0, "length_ms": 10}]
        assert bool(row["error"]) == (outcome == "failed")
    cancel.assert_called_once_with()


@pytest.mark.parametrize("mode", [probe.TtsMode.STREAMED, probe.TtsMode.INCREMENTAL])
async def test_streaming_probe_sends_options_then_spaced_text_and_retains_word_timings(monkeypatch, mode):
    monkeypatch.setattr(probe, "tts_channel", lambda: None)
    monkeypatch.setattr(probe, "TTS_INPUT_GAP_SECONDS", 0)
    sent = []
    cancel = MagicMock()

    class Call:
        def __init__(self, requests):
            self.requests = requests

        async def __aiter__(self):
            sent.extend([request async for request in self.requests])
            yield tts_pb2.StreamSynthesisResponse(
                audio_chunk=tts_pb2.AudioChunk(data=b"\x01\x00" * 80),
                word_timings=[tts_pb2.WordTiming(word="да", start_ms=0, length_ms=10)],
            )

    def stream(requests, metadata, timeout):
        assert timeout == probe.TTS_PROBE_TIMEOUT_SECONDS
        call = Call(requests)
        call.cancel = cancel
        return call

    monkeypatch.setattr(probe, "SynthesizerStub", lambda channel: SimpleNamespace(StreamSynthesis=stream))
    row, audio = await probe.measure_tts(mode, "Да. Конечно.", "lera", "friendly", 8000)
    assert row["error"] is None and len(audio) == 160
    assert sent[0].HasField("options")
    assert sent[0].options.voice == "lera"
    assert sent[0].options.role == "friendly"
    assert sent[0].options.output_audio_spec.raw_audio.sample_rate_hertz == 8000
    inputs = [request.synthesis_input.text for request in sent if request.HasField("synthesis_input")]
    assert "".join(inputs).strip() == "Да. Конечно."
    assert len(inputs) == (2 if mode is probe.TtsMode.INCREMENTAL else 1)
    assert sum(request.HasField("force_synthesis") for request in sent) == (
        2 if mode is probe.TtsMode.INCREMENTAL else 0
    )
    assert row["events"][-1]["words"] == [{"word": "да", "start_ms": 0, "length_ms": 10}]
    cancel.assert_called_once_with()


async def test_failed_tts_attempt_makes_the_cli_fail_and_close_transport(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["probe_speechkit_matrix", "--lane", "tts"])
    monkeypatch.setattr(probe.CONFIG, "YANDEX_API_KEY", "test")
    monkeypatch.setattr(probe.CONFIG, "YANDEX_FOLDER_ID", "test")
    run = AsyncMock(return_value=[{"error": "provider failed"}])
    close = AsyncMock()
    monkeypatch.setattr(probe, "run_tts_lane", run)
    monkeypatch.setattr(probe, "print_tts", lambda rows: None)
    monkeypatch.setattr(probe, "close_tts_channels", close)
    assert await probe.main() == 1
    run.assert_awaited_once()
    close.assert_awaited_once()


def test_chain_delivery_includes_playout_and_missing_audio_is_not_zero_latency():
    events = [{"kind": "audio", "at_s": 2.0, "bytes": 48000}, {"kind": "audio", "at_s": 3.5, "bytes": 24000}]
    assert chain.delivered_timing(events, 1.0, 24000) == {
        "first_audio_s": 1.0,
        "estimated_playout_s": 3.0,
        "underflow_s": 0.5,
    }
    assert chain.delivered_timing([], 1.0, 24000)["first_audio_s"] is None


def test_chain_price_checks_require_both_current_prices_and_reject_retained_wrong_prices():
    assert chain.chain_outcome("threshold_down_10_to_9", 2, "3700 рублей за одну, за девять — 33300 рублей")
    assert chain.chain_outcome(
        "threshold_down_10_to_9",
        2,
        "Три тысячи семьсот рублей за одну, за девять — тридцать три тысячи триста рублей, девять на три тысячи семьсот",
    )
    assert chain.chain_outcome(
        "threshold_up_9_to_10", 2, "Цена за одну три тысячи двести рублей, за все десять тридцать две тысячи рублей"
    )
    assert not chain.chain_outcome("threshold_down_10_to_9", 2, "3200 рублей за одну, за девять — 28800 рублей")
    assert not chain.chain_outcome("threshold_down_10_to_9", 2, "3700 рублей за одну")
    assert not chain.chain_outcome("threshold_down_10_to_9", 2, "Сейчас уточню")
    assert not chain.chain_outcome("threshold_down_10_to_9", 2, "4500 за одну. 3700 за одну, 33300 за всех")
    assert not chain.chain_outcome(
        "threshold_down_10_to_9",
        2,
        "Четыре тысячи пятьсот за одну. Три тысячи семьсот за одну, тридцать три тысячи триста за всех",
    )
    assert not chain.chain_outcome("threshold_down_10_to_9", 2, "3700,50 за одну, 33300 за всех")


@pytest.mark.parametrize("failure", [None, "chat", "synthesis", "truncated"])
async def test_cascade_streams_before_chat_completion_and_preserves_partial_audio_on_failure(monkeypatch, failure):
    emitted = asyncio.Event()
    closed = []

    class Chat:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed.append("chat")

        async def __aiter__(self):
            yield SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(content="Первый ответ. "), finish_reason=None)],
            )
            await emitted.wait()
            if failure == "chat":
                raise ValueError("chat failed")
            yield SimpleNamespace(
                usage=None,
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="Второй ответ."),
                        finish_reason="length" if failure == "truncated" else "stop",
                    )
                ],
            )

    class Synthesis:
        def __init__(self, requests):
            self.requests = requests

        async def __aiter__(self):
            async for request in self.requests:
                if request.HasField("synthesis_input"):
                    yield tts_pb2.StreamSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=b"\x01\x00" * 80))
                    emitted.set()
                    if failure == "synthesis":
                        raise ValueError("synthesis failed")

        def cancel(self):
            closed.append("synthesis")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=Chat()))))
    monkeypatch.setattr(chain, "get_yandex_provider", lambda: SimpleNamespace(client=client))
    monkeypatch.setattr(chain, "tts_channel", lambda: None)
    monkeypatch.setattr(
        chain,
        "SynthesizerStub",
        lambda channel: SimpleNamespace(StreamSynthesis=lambda requests, **kwargs: Synthesis(requests)),
    )
    capture = chain.ChainCapture(0)
    prompt = chain.chain_prompt(chain.SALES)
    if failure:
        with pytest.raises(ExceptionGroup):
            await chain.cascade_answer("test", prompt, [], capture, "sofia", "casual")
        assert capture.status is not CompletionStatusEnum.COMPLETED
    else:
        await chain.cascade_answer("test", prompt, [], capture, "sofia", "casual")
        assert capture.status is CompletionStatusEnum.COMPLETED
        kinds = [event["kind"] for event in capture.events]
        assert kinds.index("audio") < kinds.index("chat_done")
    assert capture.audio
    assert capture.text.startswith("Первый ответ.")
    assert sorted(closed) == ["chat", "synthesis"]
    native = chain.build_yandex_session_update("sofia", "casual", prompt, [], None, True)
    assert (
        client.chat.completions.create.call_args.kwargs["messages"][0]["content"] == native["session"]["instructions"]
    )


async def test_failed_chain_turn_fails_the_existing_probe_entrypoint(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys, "argv", ["probe_speechkit_matrix", "--lane", "chain", "--output", str(tmp_path / "unused")]
    )
    monkeypatch.setattr(probe.CONFIG, "YANDEX_API_KEY", "test")
    monkeypatch.setattr(probe.CONFIG, "YANDEX_FOLDER_ID", "test")
    monkeypatch.setattr(
        probe,
        "run_chain_lane",
        AsyncMock(return_value=[{"error": None, "turns": [{"passed": True}, {"passed": True}, {"passed": False}]}]),
    )
    monkeypatch.setattr(probe, "close_tts_channels", AsyncMock())
    assert await probe.main() == 1
