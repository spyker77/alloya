import asyncio
import contextvars
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from src.ai.models import SYNTHESIS_MODEL, Unit
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.dtmf import DTMF_INPUT_PREFIX
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import StreamingSynthesisUsage, SynthesizedSpeech
from tests._transcript import line_synthesizer
from tests.handlers import _replay
from tests.handlers._factories import native_response_created
from tests.handlers._replay import (
    _EMPTY_RESPONSE,
    _audio,
    _caller_said,
    _delivery_leg,
    _drive_clock,
    _spoken,
    _Tape,
)

pytestmark = pytest.mark.usefixtures("replay_boundaries")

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
        st.just(("failed_done",)),
        st.just(("cancelled_done",)),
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
        case "failed_done" | "cancelled_done":
            status = "failed" if event[0] == "failed_done" else "cancelled"
            return {"type": "response.done", "response": {"status": status, "output": []}}
    return None


_DRIVE_RUN: contextvars.ContextVar[object | None] = contextvars.ContextVar("cp_drive_run", default=None)


class _SwallowedErrors(logging.Handler):
    def __init__(self, run: object) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []
        self._run = run

    def emit(self, record: logging.LogRecord) -> None:
        if record.exc_info and _DRIVE_RUN.get() is self._run:
            self.records.append(record)


def _pending_background_tasks(handler: object) -> list[asyncio.Task]:
    owners = [handler, getattr(handler, "tasks", None)]
    return [
        value
        for owner in owners
        if owner is not None
        for value in vars(owner).values()
        if isinstance(value, asyncio.Task) and not value.done()
    ]


async def _drain_background_tasks(handler: object) -> None:
    pending = _pending_background_tasks(handler)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


async def _drive(leg: str, events: list[tuple]) -> None:
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape([])
    h.provider_ws = tape

    run = object()
    _DRIVE_RUN.set(run)
    catcher = _SwallowedErrors(run)
    logging.getLogger().addHandler(catcher)
    try:
        response_id = "resp_orphan"
        for index, event in enumerate(events):
            match event[0]:
                case "speech_started":
                    await h._cp_leg_speech_started()
                    clock.advance(0.3)
                case "speech_stopped":
                    await h._cp_leg_speech_stopped()
                    clock.advance(0.3)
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
                    raw = _raw(event, chunk)
                    if event[0] == "created":
                        response_id = f"resp_soup_{index}"
                        raw = native_response_created(h, response_id)
                    elif event[0] == "audio":
                        raw["response_id"] = response_id
                    elif event[0] in {"done", "empty_done", "failed_done", "cancelled_done"}:
                        raw = dict(raw, response=dict(raw["response"], id=response_id))
                        raw["response"].setdefault("status", "completed")
                    elif event[0] == "caller":
                        raw["item_id"] = f"caller_soup_{index}"
                    await h._cp_dispatch_provider_event(raw)
                    clock.advance(0.3)
        await h._cp_await_tail()
    finally:
        await _drain_background_tasks(h)
        logging.getLogger().removeHandler(catcher)

    assert _pending_background_tasks(h) == []

    swallowed = [f"{r.name}: {r.getMessage()}" for r in catcher.records]
    assert swallowed == []

    for text in spoken_texts(h):
        for token in MACHINERY_TOKENS:
            assert token not in text

    caller_inputs = sum(event[0] == "caller" for event in events)
    keypad_commits = sum(
        message.get("type") == "conversation.item.create"
        and any(
            part.get("type") == "input_text" and part.get("text", "").startswith(DTMF_INPUT_PREFIX)
            for part in message.get("item", {}).get("content", [])
        )
        for message in tape.sent
    )
    compensations = dict(h._cp_compensations or {})
    assert [k for k in compensations if k.startswith("invariant_")] == []
    continuations = compensations.get("provider_truncated_done", 0)
    stalls = compensations.get("provider_midstream_stall", 0)
    reprompts = compensations.get("dead_turn_reprompt", 0)
    remedies = compensations.get("response_owed", 0)
    redrives = sum(1 for m in tape.sent if m.get("type") == "response.create")
    assert redrives <= caller_inputs + keypad_commits + continuations + stalls + reprompts + remedies + 1

    assert h.turn.played_ms() >= 0
    assert h.turn.heard_ms is None or h.turn.heard_ms >= 0


@given(events=EVENTS)
@example(
    events=[
        ("created",),
        ("caller", "я хотел спросить про"),
        ("audio", "A"),
        ("caller", "а сколько это стоит"),
        ("tick_stalled",),
        ("created",),
        ("tick_stalled",),
    ]
)
async def test_any_event_soup_leaves_the_web_control_plane_coherent(events):
    await _drive("web", events)


@given(events=EVENTS)
@example(
    events=[
        ("created",),
        ("caller", "я хотел спросить про"),
        ("audio", "A"),
        ("caller", "а сколько это стоит"),
        ("tick_stalled",),
        ("created",),
        ("tick_stalled",),
    ]
)
async def test_any_event_soup_leaves_the_telephony_control_plane_coherent(events):
    await _drive("telephony", events)


async def test_an_injected_line_meters_its_synthesis_as_vendor_spend(monkeypatch):
    handler = _replay.make_call_handler()
    handler.assistant_config.workspace_id = uuid4()
    handler.assistant_config.amplua = SimpleNamespace(value="neutral")
    handler.assistant_config.voice = SimpleNamespace(value="sofia")
    handler._cp_audio_rate = 8000
    handler._cp_speech_in_flight = 0
    handler._cp_caller_turns = 0
    handler._cp_play_pcm = AsyncMock(return_value=True)
    monkeypatch.setattr(
        control_plane_module,
        "synthesize_timed_line",
        line_synthesizer(SynthesizedSpeech(b"\x00\x00", ())),
    )

    recorded = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", recorded)

    spoken = await handler._cp_play_reengagement("x" * 300, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)

    assert spoken is True
    await handler._cp_drain_costs()
    recorded.assert_awaited_once()
    args = recorded.await_args.args
    assert args[0] == handler.assistant_config.workspace_id
    assert args[1] == handler._cp_cost_call_id
    assert args[2] is CostCategoryEnum.SPEECH_SYNTHESIS
    assert args[3] == SYNTHESIS_MODEL
    assert args[4] == {Unit.SYNTHESIS_REQUEST: 2}


async def test_synthesis_is_metered_even_when_the_caller_takes_the_turn(monkeypatch):
    handler = _replay.make_call_handler()
    handler.assistant_config.workspace_id = uuid4()
    handler.assistant_config.amplua = SimpleNamespace(value="neutral")
    handler.assistant_config.voice = SimpleNamespace(value="sofia")
    handler._cp_audio_rate = 8000
    handler._cp_speech_in_flight = 0
    handler._cp_caller_turns = 0
    played = AsyncMock()
    handler._cp_play_pcm = played

    async def synth_then_caller_speaks(text, voice, role, sample_rate, timeout, usage):
        usage.attempts.append(StreamingSynthesisUsage(len(text), 2, True))
        handler._cp_caller_turns += 1
        return SynthesizedSpeech(b"\x00\x00", ())

    monkeypatch.setattr(
        control_plane_module,
        "synthesize_timed_line",
        AsyncMock(side_effect=synth_then_caller_speaks),
    )
    recorded = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", recorded)

    spoken = await handler._cp_play_reengagement("короткая строка", HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)

    assert spoken is False
    played.assert_not_awaited()
    await handler._cp_drain_costs()
    recorded.assert_awaited_once_with(
        handler.assistant_config.workspace_id,
        handler._cp_cost_call_id,
        CostCategoryEnum.SPEECH_SYNTHESIS,
        SYNTHESIS_MODEL,
        {Unit.SYNTHESIS_REQUEST: 1},
        {"attempt": 1, "submitted_characters": len("короткая строка"), "received_bytes": 2},
    )


async def test_synthesis_failure_before_submission_creates_no_cost(monkeypatch):
    handler = _replay.make_call_handler()
    handler.assistant_config.workspace_id = uuid4()
    handler.assistant_config.amplua = SimpleNamespace(value="neutral")
    handler.assistant_config.voice = SimpleNamespace(value="sofia")
    handler._cp_audio_rate = 8000
    handler._cp_speech_in_flight = 0
    handler._cp_caller_turns = 0
    monkeypatch.setattr(
        control_plane_module,
        "synthesize_timed_line",
        AsyncMock(side_effect=RuntimeError("tts down")),
    )
    recorded = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", recorded)
    unknown = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_estimate", unknown)

    spoken = await handler._cp_play_reengagement("текст", HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)

    assert spoken is False
    await handler._cp_drain_costs()
    recorded.assert_not_awaited()
    unknown.assert_not_awaited()


async def test_a_leaked_task_from_another_test_cannot_fail_this_ones_swallowed_error_check():
    stray = logging.getLogger("src.handlers.stray")
    release = asyncio.Event()

    async def leaked_before_this_run_started():
        await release.wait()
        try:
            raise RuntimeError("left over from a previous test")
        except RuntimeError:
            stray.exception("swallowed elsewhere")

    leaked = asyncio.create_task(leaked_before_this_run_started())

    run = object()
    _DRIVE_RUN.set(run)
    catcher = _SwallowedErrors(run)
    logging.getLogger().addHandler(catcher)
    try:

        async def raised_inside_this_run():
            try:
                raise RuntimeError("ours")
            except RuntimeError:
                stray.exception("swallowed here")

        await asyncio.create_task(raised_inside_this_run())
        release.set()
        await leaked
    finally:
        logging.getLogger().removeHandler(catcher)

    assert [r.getMessage() for r in catcher.records] == ["swallowed here"]


async def test_two_keypad_flushes_around_a_truncated_answer_do_not_overdrive_the_model():
    await _drive(
        "telephony",
        [
            ("done", "У нас три тарифа: «Росток», «Дерево» и «Оазис»."),
            ("dtmf", "1"),
            ("audio", "A"),
            ("done", "Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за"),
            ("dtmf", "#"),
            ("empty_done",),
        ],
    )
