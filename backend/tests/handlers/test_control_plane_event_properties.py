import logging
from unittest.mock import AsyncMock

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.handlers.test_realtime_replay import (
    _EMPTY_RESPONSE,
    _audio,
    _caller_said,
    _delivery_leg,
    _drive_clock,
    _spoken,
    _Tape,
)

from src.handlers.call_helpers.constants import TIMEOUTS

settings.register_profile(
    "event_soup",
    max_examples=120,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile("event_soup")

MACHINERY_TOKENS = ('{"', "<tool_result", "[TOOL_CALL_START]", "```")
CALLER_LINES = (
    "а сколько это стоит",
    "привет, расскажите про услуги",
    "ага",
    "запишите меня на завтра на два часа дня",
    "я хотел спросить про",
    "мне нужно записаться на",
)
SPOKEN_LINES = (
    "У нас три тарифа: «Росток», «Дерево» и «Оазис».",
    "Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за",
    'сейчас проверю. <tool_result>{"slots":["14:00"]}</tool_result>',
    "Секунду, передаю вас специалисту.",
    'хорошо, записываю. {"services":[{"id":101}]} что-нибудь ещё?',
    "",
)

EVENTS = st.lists(
    st.one_of(
        st.just(("speech_started",)),
        st.just(("speech_stopped",)),
        st.sampled_from(CALLER_LINES).map(lambda t: ("caller", t)),
        st.just(("created",)),
        st.sampled_from(("A", "B", "C")).map(lambda i: ("audio", i)),
        st.sampled_from(SPOKEN_LINES).map(lambda t: ("done", t)),
        st.just(("empty_done",)),
        st.just(("tick_small",)),
        st.just(("tick_stalled",)),
        st.just(("error_transient",)),
        st.just(("error_recoverable",)),
        st.just(("patience_release",)),
        st.sampled_from(("1", "8", "#")).map(lambda d: ("dtmf", d)),
    ),
    min_size=4,
    max_size=14,
)


def _raw(event: tuple, chunk: str) -> dict | None:
    match event[0]:
        case "speech_started":
            return {"type": "input_audio_buffer.speech_started"}
        case "speech_stopped":
            return {"type": "input_audio_buffer.speech_stopped"}
        case "caller":
            return _caller_said(event[1])
        case "created":
            return {"type": "response.created"}
        case "audio":
            return _audio(event[1], chunk)
        case "done":
            return _spoken(event[1]) if event[1] else _EMPTY_RESPONSE
        case "empty_done":
            return _EMPTY_RESPONSE
        case "error_transient":
            return {
                "type": "error",
                "error": {"message": "Runtime error: 503: null", "type": "server_error", "code": None},
            }
        case "error_recoverable":
            return {
                "type": "error",
                "error": {"message": "Runtime error: WAITING_FOR_TOOL_RESULT", "type": "server_error"},
            }
    return None


class _SwallowedErrors(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.exc_info:
            self.records.append(record)


async def _drive(leg: str, events: list[tuple]) -> None:
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    h._cp_arm_greeting_vad = AsyncMock()
    clock = _drive_clock(h)
    tape = _Tape([raw for e in events if (raw := _raw(e, chunk)) is not None])
    h.provider_ws = tape

    catcher = _SwallowedErrors()
    logging.getLogger().addHandler(catcher)
    try:
        iterator = tape.__aiter__()
        for event in events:
            match event[0]:
                case "tick_small":
                    clock.advance(1.0)
                    await h._cp_tick_response_debt()
                case "tick_stalled":
                    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 1.0)
                    await h._cp_tick_response_debt()
                case "patience_release":
                    clock.advance(2.0)
                    await h._cp_release_patience_now()
                case "dtmf":
                    if hasattr(h, "dtmf_handler"):
                        await h.dtmf_handler.handle_digit(event[1], h.provider_ws)
                        clock.advance(0.3)
                case _:
                    raw = await anext(iterator)
                    await h._cp_dispatch_provider_event(raw)
                    clock.advance(0.3)
        await h._cp_await_tail()
    finally:
        if h._patience_task is not None and not h._patience_task.done():
            h._patience_task.cancel()
        logging.getLogger().removeHandler(catcher)

    swallowed = [f"{r.name}: {r.getMessage()}" for r in catcher.records]
    assert swallowed == []

    for text in spoken_texts(h):
        for token in MACHINERY_TOKENS:
            assert token not in text

    caller_turns = h._cp_caller_turns  # spoken turns AND keypad flushes; every accepted turn may drive one create
    compensations = dict(h._cp_compensations or {})
    assert [k for k in compensations if k.startswith("invariant_")] == []
    continuations = compensations.get("provider_truncated_done", 0)
    stalls = compensations.get("provider_midstream_stall", 0)
    redrives = sum(1 for m in tape.sent if m.get("type") == "response.create")
    assert redrives <= caller_turns + continuations + stalls + 1

    assert h.turn.played_ms() >= 0
    assert h.turn.heard_ms is None or h.turn.heard_ms >= 0


@given(events=EVENTS)
async def test_any_event_soup_leaves_the_web_control_plane_coherent(events):
    await _drive("web", events)


@given(events=EVENTS)
async def test_any_event_soup_leaves_the_telephony_control_plane_coherent(events):
    await _drive("telephony", events)
