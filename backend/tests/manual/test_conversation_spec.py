from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.manual import _caller_bridge as bridge
from tests.manual import _conversation_spec as spec
from tests.manual import eval_voice, probe_realtime_caller


@pytest.mark.parametrize(
    "ordering",
    ["valid", "early_end", "unsent_goodbye", "generated_only", "late_goodbye", "merged", "corrected_goodbye"],
)
async def test_goodbye_scorers_require_the_observed_separate_caller_turn(monkeypatch, ordering):
    scenario = next(case for case in spec.SCENARIOS if case.name == "ends_call_on_goodbye")
    assert "дословно спроси: «Какой адрес салона?»" in scenario.persona
    call = SimpleNamespace(hooks=[], events=[], ended=False, ended_frame=None, error=None, audio_bytes=96_000)
    sent = []

    def emit(frame):
        event = {**frame, "at": float(len(call.events) + 1)}
        call.events.append(event)
        for hook in call.hooks:
            hook(frame, event)
        if frame["type"] == "call_ended":
            call.ended = True
            call.ended_frame = frame

    def transcript(speaker, text, sequence):
        emit({"type": "transcript", "speaker": speaker, "text": text, "sequence": sequence})

    async def greet():
        transcript("assistant", "Чем могу помочь?", 0)
        return True

    async def persona(*_args):
        if not sent:
            return "Какой адрес салона?" + (" Спасибо, до свидания!" if ordering == "merged" else "")
        if ordering == "unsent_goodbye":
            emit({"type": "call_ended", "reason": "assistant_request"})
        return "Спасибо, до свидания!"

    async def speak(line):
        sent.append(line)
        if len(sent) == 2 and ordering == "late_goodbye":
            emit({"type": "call_ended", "reason": "assistant_request"})
        if len(sent) == 1 or ordering != "generated_only":
            transcript("user", line, 1 if len(sent) == 1 else 3)
        if len(sent) == 2 and ordering == "corrected_goodbye":
            transcript("user", "Спасибо, ещё подскажите время работы?", 3)
        return float(len(call.events))

    async def reply(_since):
        if len(sent) == 1:
            transcript("assistant", "Улица Тверская, дом 12.", 2)
        else:
            transcript("assistant", "До свидания!", 4)
        if not call.ended and (len(sent) == 2 or ordering in {"early_end", "merged"}):
            emit({"type": "call_ended", "reason": "assistant_request"})
        return True

    call.wait_greeting = greet
    call.speak = speak
    call.wait_reply = reply
    call.linger = AsyncMock()
    call.end = AsyncMock()

    @asynccontextmanager
    async def connect(*_args):
        yield call

    monkeypatch.setattr(spec, "web_call", connect)
    monkeypatch.setattr(spec, "_persona_next", persona)
    monkeypatch.setattr(spec, "caller_clip", lambda text: text)
    monkeypatch.setattr(spec.asyncio, "sleep", AsyncMock())
    result = await spec.persona_conversation("token", "assistant", scenario.persona, False)
    wire = bridge.BridgeRun(
        conv=result,
        transcript_events=[event for event in call.events if event["type"] == "transcript"]
        + [{"type": "transcript", "speaker": "caller", "text": "Спасибо, до свидания!", "at": 3.5}],
        events=[
            {"type": "server_end", "frame": event, "at": event["at"]}
            for event in call.events
            if event["type"] == "call_ended"
        ],
    )
    ctx = SimpleNamespace(output=result, metadata=scenario.expect)
    checks = {
        key: value
        for evaluator in eval_voice._build_dataset([scenario.name]).evaluators
        for key, value in evaluator.evaluate(ctx).items()
    }
    verdicts = {
        "voice": all(checks.values()),
        "realtime": probe_realtime_caller._deterministic_ok(
            bridge.conversation_result(wire, [], {}, []), scenario.expect
        ),
    }
    assert verdicts == {"voice": ordering == "valid", "realtime": ordering == "valid"}
    assert call.end.await_count == 0


@pytest.mark.parametrize("terminal", ["before_sentinel", "during_linger", "missing"])
@pytest.mark.parametrize("may_hang_up", [False, True])
async def test_exact_end_observes_server_closure_before_client_cleanup(monkeypatch, terminal, may_hang_up):
    events = []
    call = SimpleNamespace(hooks=[], ended=False, ended_frame=None, error=None, audio_bytes=100)

    def emit(frame):
        for hook in call.hooks:
            hook(frame, frame)
        if frame["type"] == "call_ended":
            call.ended = True
            call.ended_frame = frame

    async def greet():
        emit({"type": "transcript", "speaker": "assistant", "text": "Чем могу помочь?"})
        return True

    async def speak(line):
        events.append(("caller", line))
        return 1.0

    async def reply(_since):
        emit({"type": "transcript", "speaker": "assistant", "text": "Тверская, 12. До свидания!"})
        if terminal == "before_sentinel":
            emit({"type": "call_ended", "reason": "assistant_request"})
        return True

    async def linger(seconds):
        events.append(("linger", seconds))
        if terminal == "during_linger":
            emit({"type": "call_ended", "reason": "assistant_request"})

    async def end():
        events.append(("client_end",))
        emit({"type": "call_ended", "reason": "client_end"})

    call.wait_greeting = greet
    call.speak = speak
    call.wait_reply = reply
    call.linger = linger
    call.end = end

    @asynccontextmanager
    async def connect(*_args):
        yield call

    persona = AsyncMock(side_effect=["Какой адрес? Спасибо, до свидания!", spec.END])
    monkeypatch.setattr(spec, "web_call", connect)
    monkeypatch.setattr(spec, "_persona_next", persona)
    monkeypatch.setattr(spec, "caller_clip", lambda text: text)
    monkeypatch.setattr(spec.asyncio, "sleep", AsyncMock())

    result = await spec.persona_conversation("token", "assistant", "спроси адрес", may_hang_up)

    assert events[0] == ("caller", "Какой адрес? Спасибо, до свидания!")
    assert spec.END not in result.dialogue
    assert "end_call" not in result.tools
    if terminal == "before_sentinel":
        assert events == [events[0]]
        assert persona.await_count == 1
    else:
        assert events[1] == ("linger", spec.END_LINGER_S)
        assert persona.await_count == 2
    if terminal == "missing":
        assert events[-1] == ("client_end",)
        assert result.end_reason == "client_end"
        assert (result.error is None) is may_hang_up
    else:
        assert result.end_reason == "assistant_request"
        assert result.error is None
        assert ("client_end",) not in events


@pytest.mark.parametrize(
    "reason,error,expected",
    [
        ("assistant_request", None, True),
        ("client_end", None, False),
        (None, None, False),
        ("silence_timeout", None, False),
        ("assistant_request", "receive failed", False),
    ],
)
def test_natural_goodbye_requires_terminal_evidence_not_a_tool_marker(reason, error, expected):
    output = spec.ConvResult("", "Тверская, 12. До свидания!", [], audio_bytes=100, end_reason=reason, error=error)
    ctx = SimpleNamespace(output=output, metadata=spec.Expect(end_reasons=("assistant_request",)))
    assert spec.CallEnded().evaluate(ctx) == {"normal_end": expected}
    output.tools.append("end_call")
    assert spec.CallEnded().evaluate(ctx) == {"normal_end": expected}
