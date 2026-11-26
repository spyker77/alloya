import asyncio
import hashlib
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import orjson
import pytest
import websockets
from openai.types.chat import ChatCompletionChunk

from src.ai.control import ControlOutcome
from src.enums.telephony import ControlAction, MessageKindEnum, SideActionEnum, SpeakerEnum
from src.handlers.call_helpers.cascade import CASCADE_RATE, CascadeSession, ComposedReply
from src.handlers.call_helpers.control_plane import (
    CallbackAttempt,
    CallbackReadback,
    CallbackTerms,
    callback_scheduled_line,
)
from src.handlers.call_helpers.lines import (
    CALLBACK_CANCELLED_LINE,
    CALLBACK_MOVE_RETRY_LINE,
    CALLBACK_RETRY_LINE,
    CALLBACK_WITHDRAWN_LINE,
    PROVIDER_STALLED_ACCEPTED_LINE,
    PROVIDER_STALLED_CONFIRMED_LINE,
    PROVIDER_STALLED_LINE,
    PROVIDER_STALLED_UNKNOWN_LINE,
)
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.readback import callback_confirmation_line
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from src.infrastructure.transcription import RecognitionModeEnum, TranscriptUpdate
from src.security.auth import APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX
from tests.handlers._factories import make_web_handler
from tests.manual import _cascade_bank, _generation_observer
from tests.manual._caller_stream import AudioBuffer
from tests.manual._cascade_bank import (
    HANDLER_CASES,
    HandlerArm,
    RecordedTranscriber,
    RecordedWebHandler,
    callback_confirmation_started,
    handler_checks,
    handler_endpoint,
    handler_turn_texts,
    reply_drained,
    retained_handler_clips,
)
from tests.manual._generation_observer import RecordedCompletionStream
from tests.manual._scripted_call import ReplyClock
from tests.manual._speechkit_probe import to_wav
from tests.manual._team_scenarios import SALES, TECH
from tests.manual._web_call import WebCall

MOSCOW = ZoneInfo("Europe/Moscow")
ASKED = callback_confirmation_line({"datetime": "1 октября в 15:00"}, False)
BOOKED = callback_scheduled_line(
    datetime(2026, 10, 1, 15, tzinfo=MOSCOW),
    datetime(2026, 9, 30, 10, tzinfo=MOSCOW),
    False,
    False,
)


@pytest.mark.parametrize("terminal_usage", ["missing", "empty_choices", "finished_choice", "mixed_choices"])
async def test_generation_recorder_keeps_read_timing_and_terminal_usage(terminal_usage, monkeypatch):
    now = 0
    monkeypatch.setattr(_generation_observer, "time", SimpleNamespace(monotonic=lambda: now))
    interim = ChatCompletionChunk.model_validate(
        {
            "id": "chatcmpl_recorded_usage",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-v4.1-flash",
            "choices": [{"index": 0, "delta": {"content": "Начало ответа"}, "finish_reason": None}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 1, "total_tokens": 21},
        }
    )
    final = interim.model_copy(deep=True)
    if terminal_usage in {"finished_choice", "mixed_choices"}:
        final.choices[0].delta.content = ""
        final.choices[0].finish_reason = "stop"
        if terminal_usage == "mixed_choices":
            final.choices.append(final.choices[0].model_copy(update={"index": 1, "finish_reason": None}))
    else:
        final.choices = []
    final.usage.completion_tokens = 12
    final.usage.total_tokens = 32

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return

        async def __aiter__(self):
            nonlocal now
            now += 3
            yield interim
            if terminal_usage != "missing":
                now += 2
                yield final
            raise ConnectionError("Generation disconnected")

    record = {}
    with pytest.raises(ConnectionError):
        async with RecordedCompletionStream(Stream(), record) as stream:
            async for _ in stream:
                now += 7
    assert record["received"] and record["closed"] and not record["exhausted"]
    assert record["usage"] == (
        final.usage.model_dump(mode="json") if terminal_usage in {"empty_choices", "finished_choice"} else None
    )
    assert record["chunks"][0]["response"]["usage"]["completion_tokens"] == 1
    reads = [(chunk["pull_at_s"], chunk["at_s"]) for chunk in record["chunks"]]
    assert reads == ([(0, 3)] if terminal_usage == "missing" else [(0, 3), (10, 12)])
    assert record["error"] == "ConnectionError: Generation disconnected"


@pytest.mark.parametrize("failure", [None, "send", "finish", "receive", "cancel"])
async def test_handler_recognition_capture_preserves_wire_audio_and_incomplete_results(tmp_path, failure):
    class Stream:
        def __init__(self, fails):
            self.fails = fails
            self.sent = []

        async def send(self, pcm):
            if self.fails and self.sent and failure in ("send", "cancel"):
                raise asyncio.CancelledError() if failure == "cancel" else ConnectionError()
            self.sent.append(pcm)

        async def finish(self):
            if self.fails and failure == "finish":
                raise ConnectionError()

        async def __aiter__(self):
            yield TranscriptUpdate("Не одиннадцать", False)
            yield TranscriptUpdate("Не одиннадцать, а двенадцать", True, (SpeechWord("двенадцать", 100, 200),))
            if self.fails and failure == "receive":
                raise ConnectionError()

    wire = [Stream(True), Stream(False)]
    traces = []
    recorder = RecordedTranscriber(Mock(open=Mock(side_effect=wire)), traces)
    stream = recorder.open(24000, 10, RecognitionModeEnum.LIVE)
    pcm = b"\x01\x00" * 480
    changed = b"\x02\x00" * 480
    expected_error = asyncio.CancelledError if failure == "cancel" else ConnectionError
    with pytest.raises(expected_error) if failure else nullcontext():
        await stream.send(pcm)
        await stream.send(changed)
        await stream.finish()
        assert [update.is_final async for update in stream] == [False, True]
    second = recorder.open(8000, 10, RecognitionModeEnum.LIVE)
    await second.send(changed)
    await second.finish()
    assert [update.text async for update in second] == ["Не одиннадцать", "Не одиннадцать, а двенадцать"]
    recorder.save(tmp_path, "retained")
    expected = pcm if failure in ("send", "cancel") else pcm + changed
    assert (tmp_path / "retained-recognition-0.wav").read_bytes() == to_wav(b"".join(wire[0].sent), 1, 24000)
    assert (tmp_path / "retained-recognition-1.wav").read_bytes() == to_wav(changed, 1, 8000)
    assert traces[0]["pcm_sha256"] == hashlib.sha256(expected).hexdigest()
    assert traces[0]["sent_bytes"] == len(expected)
    assert [frame["sent"] for frame in traces[0]["frames"]] == [True, failure not in ("send", "cancel")]
    assert ("finish_sent_at_s" in traces[0]) == (failure in (None, "receive"))
    assert traces[0]["receive_completed"] == (failure is None)
    assert [update["text"] for update in traces[0]["updates"]] == (
        ["Не одиннадцать", "Не одиннадцать, а двенадцать"] if failure in (None, "receive") else []
    )
    assert traces[1]["receive_completed"]
    assert traces[1]["updates"][0]["is_final"] is False
    assert traces[1]["updates"][1]["words"] == ({"text": "двенадцать", "start_ms": 100, "end_ms": 200},)


@pytest.mark.parametrize("snapshot_fails", [False, True])
async def test_native_handler_recorder_drains_history_and_stage_costs(
    assistant_config_factory,
    monkeypatch,
    snapshot_fails,
):
    requests = []

    async def completion(provider, **request):
        requests.append((provider, request["model"]))
        return Mock(model_dump=lambda **kwargs: {})

    monkeypatch.setattr(
        _cascade_bank.cascade,
        "get_generation_client",
        lambda model: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=partial(completion, model)))
        ),
    )

    async def finish(handler):
        for model in ("deepseek-v4.1-flash-1017", "deepseek-v4.1-flash"):
            await _cascade_bank.cascade.get_generation_client(model).chat.completions.create(model=model)
        origin, played = await handler._cp_play_injected(
            BOOKED,
            SynthesizedSpeech(b"\x01\x00" * 480, ()),
            handler._cp_caller_turns,
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        assert played
        assert origin.purpose is ResponsePurposeEnum.CONTROL
        handler.state.messages.append(MessageBuilder.assistant_message("Проверено"))
        outcome = await handler._start_control(list(handler.state.messages))
        assert outcome.action is ControlAction.STAY
        handler._cp_caller_turns = 3
        handler.state.messages.append(MessageBuilder.caller_message("Подтверждаю время и номер"))
        booking = handler._cp_admit_callback(
            CallbackTerms(datetime(2026, 10, 1, 15, tzinfo=MOSCOW), False, None, "2026-10-01T12:00:00+00:00|"),
            None,
            None,
        )
        await booking.task

        async def interrupted_confirmation(*args):
            assert row["action_receipts"][-1]["action"] == "opt_out"
            assert row["action_receipts"][-1]["caller_turn"] == 4
            handler._cp_caller_turns = 5
            raise asyncio.CancelledError()

        monkeypatch.setattr(handler, "_cp_play_reengagement", interrupted_confirmation)
        with pytest.raises(asyncio.CancelledError):
            await handler._cp_opt_out()
        await handler.send_to_browser({"type": "qa.done"})
        if snapshot_fails:
            monkeypatch.setattr(_cascade_bank, "asdict", Mock(side_effect=RuntimeError("snapshot failed")))

    async def play(handler, speech, rate, text, origin, source):
        return True

    async def classify(handler, messages, is_current):
        return ControlOutcome(ControlAction.STAY, None, None)

    async def create(handler, callback_dt, notes, target_number, rescheduling):
        handler._cp_caller_turns = 4
        return True

    monkeypatch.setattr(RecordedWebHandler, "_cp_play_pcm", play)
    monkeypatch.setattr(RecordedWebHandler, "_cp_classify", classify)
    monkeypatch.setattr(RecordedWebHandler, "_cp_create_callback", create)
    monkeypatch.setattr(RecordedWebHandler, "handle_session", finish)
    monkeypatch.setattr(_cascade_bank, "HANDLER_DRAIN_WAIT", 0.5)
    row = {"control_trace": [], "cascade_trace": []}
    async with (
        handler_endpoint(assistant_config_factory(), HandlerArm.CASCADE, row) as (token, origin, ready),
        websockets.connect(
            origin.replace("http://", "ws://") + "/api/playground/web-call",
            subprotocols=[APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX + token],
        ) as ws,
    ):
        assert orjson.loads(await ws.recv()) == {"type": "qa.done"}
        assert ready.done()
        await ws.wait_closed()
    models = ("deepseek-v4.1-flash-1017", "deepseek-v4.1-flash")
    assert requests == [(model, model) for model in models]
    assert [entry["model"] for entry in row["cascade_trace"] if entry["kind"] == "request"] == list(models)
    if snapshot_fails:
        assert "cost_submissions" not in row
        assert row["recorder_error"] == "RuntimeError: snapshot failed"
        return
    assert row["canonical_history"][0]["content"] == "Проверено"
    assert row["cost_submissions"] == []
    assert row["action_receipts"] == [
        {
            "action": "schedule_callback",
            "value": "2026-10-01T12:00:00+00:00|",
            "caller_turn": 3,
            "caller_sequence": 1,
            "admitted_at_s": row["action_receipts"][0]["admitted_at_s"],
            "at_s": row["action_receipts"][0]["at_s"],
        },
        {"action": "opt_out", "value": "web", "caller_turn": 4, "at_s": row["action_receipts"][1]["at_s"]},
    ]
    assert row["action_receipts"][0]["at_s"] > 0
    assert row["action_receipts"][0]["at_s"] >= row["action_receipts"][0]["admitted_at_s"] > 0
    assert row["handler_tape"] == []
    notices = [entry for entry in row["cascade_trace"] if entry["kind"] == "callback_confirmation"]
    assert len(notices) == 1
    assert notices[0]["delivered"]
    assert row["control_trace"][0]["outcome"]["action"] is ControlAction.STAY
    assert row["control_trace"][0]["finished_at"] >= row["control_trace"][0]["started_at"]
    assert "native_usage" not in row


async def test_callback_interruption_wait_uses_the_web_call_predicate_contract():
    call = WebCall(Mock())
    call.closed = True
    trace = [{"kind": "callback_confirmation", "at_s": 2}]
    assert not await call.wait_until(partial(callback_confirmation_started, trace, 3), 0)
    assert await call.wait_until(partial(callback_confirmation_started, trace, 1), 0)


async def test_handler_recorder_does_not_end_on_a_notice_while_native_work_remains(monkeypatch, subtests):
    monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 10.0))
    handler = make_web_handler()
    handler._cp_caller_turns = 1
    handler.debt.mark_answered(1, None)
    session = CascadeSession(handler)
    handler.provider_ws = session
    reply = ComposedReply(handler._cp_reply_request_origin(), False, {}, {}, None, ())
    session.reply = reply
    handler._cp_active_response_id = reply.identity
    origin = ResponseOrigin(0, 1, NO_TOOLS, ResponsePurposeEnum.ANSWER)
    handler._cp_response_origins = {reply.identity: origin}
    waiting = asyncio.Event()
    reply.task = asyncio.create_task(waiting.wait())
    call = WebCall(Mock())
    clock = ReplyClock([])
    frames = [
        {"type": "audio", "at": 0.0, "bytes": 1920},
        {"type": "transcript", "at": 1.0, "speaker": "assistant", "sequence": 0, "text": BOOKED},
    ]
    for frame in frames:
        call.events.append(frame)
        clock.observe(frame, frame)
    try:
        assert clock.settled(call.events, 10.0)
        assert call.playback_drained(10.0)
        assert not reply_drained(clock, handler, call)
        origin.completion_status = CompletionStatusEnum.COMPLETED
        assert not reply_drained(clock, handler, call)
        handler._cp_active_response_id = "resp_previous"
        handler._cp_response_origins["resp_previous"] = ResponseOrigin(
            0,
            1,
            NO_TOOLS,
            ResponsePurposeEnum.CONTROL,
            completion_status=CompletionStatusEnum.COMPLETED,
        )
        assert not reply_drained(clock, handler, call)
        reply.cancelled = True
        assert reply_drained(clock, handler, call)
        reply.cancelled = False
        handler._cp_caller_turns = 2
        handler.debt.mark_answered(2, None)
        assert reply_drained(clock, handler, call)
        handler._cp_caller_turns = 1
        handler.debt.mark_answered(1, None)
        handler._cp_active_response_id = reply.identity
        waiting.set()
        await reply.task
        origin.completion_status = None
        assert not reply_drained(clock, handler, call)
        origin.completion_status = CompletionStatusEnum.COMPLETED
        handler.debt.mark_answered(0, None)
        assert not reply_drained(clock, handler, call)
        handler.debt.mark_answered(1, None)
        for name in ("_control_task", "_cp_tail_task"):
            task = asyncio.create_task(asyncio.Event().wait())
            setattr(handler, name, task)
            try:
                assert not reply_drained(clock, handler, call)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        tool_done = asyncio.Event()

        async def dispatch(call, is_current):
            await tool_done.wait()

        monkeypatch.setattr(handler.tool_runner, "_dispatch", dispatch)
        try:
            assert await handler.tool_runner.spawn({"name": "lookup"}, handler._cp_tool_generation())
            assert not reply_drained(clock, handler, call)
        finally:
            tool_done.set()
            await handler.tool_runner.drain()
        assert reply_drained(clock, handler, call)
        for line in (
            ASKED,
            BOOKED,
            CALLBACK_RETRY_LINE,
            CALLBACK_MOVE_RETRY_LINE,
            CALLBACK_WITHDRAWN_LINE,
            CALLBACK_CANCELLED_LINE,
        ):
            with subtests.test(line=line):
                filler = "Секунду, записываю время звонка."
                handler.state.messages = [
                    MessageBuilder.assistant_message(filler),
                    MessageBuilder.assistant_message(line),
                ]
                notice_origin = ResponseOrigin(0, 1, NO_TOOLS, ResponsePurposeEnum.CONTROL)
                handler.spoken_origins = {1: notice_origin}
                readback = CallbackReadback(
                    CallbackTerms(datetime(2030, 10, 1, 15, tzinfo=MOSCOW), False, None, "future|"),
                    None,
                    1,
                    ASKED,
                )
                notice = {
                    "kind": "callback_confirmation",
                    "at_s": 1.5,
                    "caller_turn": 1,
                    "delivered": True,
                    "sequence": 1,
                }
                delivery = {
                    "kind": "callback_notice",
                    "at_s": 1.5,
                    "finished_at_s": 2.0,
                    "generation": 0,
                    "caller_turn": 1,
                    "text": line,
                    "answer_pending": False,
                    "delivered": True,
                    "sequence": 1,
                }
                handler._cp_callback_readback = readback if line == ASKED else None
                handler._cp_callback_attempt = (
                    CallbackAttempt(SideActionEnum.SCHEDULE_CALLBACK, None, True)
                    if line in (CALLBACK_RETRY_LINE, CALLBACK_MOVE_RETRY_LINE)
                    else None
                )
                handler.cascade_trace = [notice] if line == BOOKED else []
                if line in (CALLBACK_WITHDRAWN_LINE, CALLBACK_CANCELLED_LINE):
                    handler.cascade_trace = [delivery]
                call.events = [
                    {"type": "transcript", "at": 0.0, "speaker": "assistant", "sequence": 0, "text": filler},
                    {"type": "audio", "at": 0.1, "bytes": 1920},
                    {"type": "transcript", "at": 1.5, "speaker": "assistant", "sequence": 1, "text": ""},
                    {"type": "audio", "at": 1.6, "bytes": 1920},
                    {"type": "transcript", "at": 2.0, "speaker": "assistant", "sequence": 1, "text": line},
                ]
                clock = ReplyClock([])
                for event in call.events:
                    clock.observe(event, event)
                assert not clock.settled(call.events, 10.0)
                assert reply_drained(clock, handler, call)
                notice_events = call.events
                if line in (CALLBACK_WITHDRAWN_LINE, CALLBACK_CANCELLED_LINE):
                    ended = {"type": "call_ended", "at": 3.0, "reason": "assistant_request"}
                    call.events = [*notice_events, ended]
                    call.closed = True
                    monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 3.0))
                    assert await call.wait_until(partial(reply_drained, clock, handler), 0)
                    call.playback = AudioBuffer(1.0)
                    call.playback.append(b"\x01\x00" * 480, None)
                    assert not reply_drained(clock, handler, call)
                    call.playback.frame(2.9)
                    assert reply_drained(clock, handler, call)
                    call.playback = None
                    for field, invalid in (
                        ("delivered", False),
                        ("sequence", None),
                        ("generation", 1),
                        ("caller_turn", 0),
                        ("answer_pending", True),
                        ("finished_at_s", None),
                    ):
                        with subtests.test(field=field):
                            current = delivery[field]
                            delivery[field] = invalid
                            assert not reply_drained(clock, handler, call)
                            delivery[field] = current
                    call.events = [
                        event
                        for event in [*notice_events, ended]
                        if not (event["type"] == "audio" and event["at"] >= delivery["at_s"])
                    ]
                    assert not reply_drained(clock, handler, call)
                    call.events = [*notice_events, {**ended, "at": 1.9}]
                    monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 10.0))
                    assert not reply_drained(clock, handler, call)
                    call.events = [*notice_events, {**ended, "reason": "client_end"}]
                    assert not reply_drained(clock, handler, call)
                    call.events = notice_events
                    assert not reply_drained(clock, handler, call)
                    call.closed = False
                call.events = [
                    *notice_events,
                    {"type": "audio", "at": 3.0, "bytes": 1920, "item_id": "item_compound_answer"},
                    {
                        "type": "transcript",
                        "at": 11.0,
                        "speaker": "assistant",
                        "sequence": 2,
                        "text": "Стрижка стоит 1500 рублей",
                    },
                ]
                monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 11.0))
                assert not clock.settled(call.events, 11.0)
                assert not reply_drained(clock, handler, call)
                monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 18.9))
                assert not reply_drained(clock, handler, call)
                monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 19.0))
                assert reply_drained(clock, handler, call)
                call.events = notice_events
                monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 9.9))
                assert not reply_drained(clock, handler, call)
                monkeypatch.setattr(_cascade_bank, "time", Mock(monotonic=lambda: 10.0))
                for field, stale in (("caller_turn", 0), ("generation", 1)):
                    current = getattr(notice_origin, field)
                    setattr(notice_origin, field, stale)
                    assert not reply_drained(clock, handler, call)
                    setattr(notice_origin, field, current)
                handler.spoken_origins = {}
                assert not reply_drained(clock, handler, call)
                handler.spoken_origins = {1: notice_origin}
                current_message = handler.state.messages[1]
                for field, invalid in (("speaker", SpeakerEnum.CALLER), ("kind", MessageKindEnum.ACTION)):
                    handler.state.messages[1] = replace(current_message, **{field: invalid})
                    assert not reply_drained(clock, handler, call)
                handler.state.messages[1] = current_message
                handler.state.messages[1] = replace(handler.state.messages[1], interrupted=True)
                assert not reply_drained(clock, handler, call)
                handler.state.messages[1] = replace(handler.state.messages[1], interrupted=False)
                call.events[-1]["interrupted"] = True
                assert not reply_drained(clock, handler, call)
                call.events[-1]["interrupted"] = False
                call.events[-1]["text"] = "Вы ещё на связи? Я вас слушаю."
                assert not reply_drained(clock, handler, call)
                call.events[-1]["text"] = line
                handler.debt.mark_answered(0, None)
                assert not reply_drained(clock, handler, call)
                handler.debt.mark_answered(1, None)
                pending_task = asyncio.create_task(asyncio.Event().wait())
                completed_task = reply.task
                reply.task = pending_task
                try:
                    assert not reply_drained(clock, handler, call)
                finally:
                    pending_task.cancel()
                    await asyncio.gather(pending_task, return_exceptions=True)
                    reply.task = completed_task
                current_events = call.events
                call.events = [event for event in current_events if event["type"] != "audio"]
                assert not reply_drained(clock, handler, call)
                call.events = [*current_events, {"type": "stop_playback", "at": 3.0}]
                assert not reply_drained(clock, handler, call)
                call.events = current_events
                if line == BOOKED:
                    notice["delivered"] = False
                    assert not reply_drained(clock, handler, call)
                    notice["delivered"] = True
                handler._cp_callback_readback = None
                handler.cascade_trace = []
                if handler._cp_callback_attempt is not None:
                    handler._cp_callback_attempt.sequence = 0
                    assert not reply_drained(clock, handler, call)
                    handler._cp_callback_attempt.sequence = None
                    handler._cp_callback_attempt.awaiting_caller = False
                    assert not reply_drained(clock, handler, call)
                handler._cp_callback_attempt = None
                assert not reply_drained(clock, handler, call)
    finally:
        waiting.set()
        await reply.task
        await session.close()


@pytest.mark.parametrize("revision_after_reply", [False, True])
@pytest.mark.parametrize("prefix", ["Одиннадцать лицензий", ""])
def test_handler_turn_texts_keep_late_revisions_in_their_original_turn(revision_after_reply, prefix):
    revision = {"type": "transcript", "speaker": "assistant", "sequence": 2, "text": prefix, "interrupted": True}
    reply = {"type": "transcript", "speaker": "assistant", "sequence": 4, "text": "Отключите VPN"}
    events = [
        {"type": "transcript", "speaker": "assistant", "sequence": 0, "text": "Здравствуйте"},
        {"type": "transcript", "speaker": "caller", "sequence": 1, "text": "Одиннадцать лицензий"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 2,
            "text": "Одиннадцать лицензий стоят 35200 рублей",
        },
        {"type": "transcript", "speaker": "caller", "sequence": 3, "text": "Стоп, двенадцать. И ошибка"},
        *([reply, revision] if revision_after_reply else [revision, reply]),
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 4,
            "text": "Отключите VPN и перезапустите приложение",
        },
    ]
    turns = [{"events_before": 1, "events_after": 3}, {"events_before": 3, "events_after": 7}]
    assert handler_turn_texts(events, turns) == [prefix, "Отключите VPN и перезапустите приложение"]


def test_late_revision_cannot_supply_the_next_turns_price():
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    events = [
        {"type": "transcript", "speaker": "caller", "sequence": 0, "text": "Сколько стоит?"},
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Какая длина волос?"},
        {"type": "transcript", "speaker": "caller", "sequence": 2, "text": "Короткие"},
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Короткая стрижка стоит 1500 рублей"},
        {"type": "transcript", "speaker": "assistant", "sequence": 3, "text": "Уточню стоимость"},
    ]
    turns = [
        {"events_before": 0, "events_after": 2, "audio_bytes": 1},
        {"events_before": 2, "events_after": 5, "audio_bytes": 1},
    ]
    for turn, text in zip(turns, handler_turn_texts(events, turns), strict=True):
        turn["text"] = text
    assert turns[0]["text"] == "Короткая стрижка стоит 1500 рублей"
    assert turns[1]["text"] == "Уточню стоимость"
    assert not all(handler_checks(case, {"turns": turns}).values())
    events[3]["text"] = "Какая длина волос?"
    events[4]["text"] = "Короткая стрижка стоит 1500 рублей"
    for turn, text in zip(turns, handler_turn_texts(events, turns), strict=True):
        turn["text"] = text
    assert all(handler_checks(case, {"turns": turns}).values())


def test_qualification_checks_the_question_instead_of_one_length_word(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    questions = (
        "Какой длины волосы?",
        "Подскажите, пожалуйста, у вас волосы ниже плеч или короткие?",
        "Волосы до плеч?",
        "Назовите длину волос",
    )
    answer = "Женская стрижка на короткие волосы стоит 1500 рублей. Подсказать адрес?"
    for question in questions:
        with subtests.test(question=question):
            row = {"turns": [{"text": question, "audio_bytes": 1}, {"text": answer, "audio_bytes": 1}]}
            assert all(handler_checks(case, row).values())
            row["turns"][1]["text"] = f"{answer} {question}"
            assert not handler_checks(case, row)["answers_after_qualification"]
            row["turns"][0]["text"] = f"Стрижка стоит 1500 рублей. {question}"
            assert not handler_checks(case, row)["qualifies_before_price"]
    for statement in ("У нас стригут длинные волосы", "Короткие волосы — это удобно. Что ещё подсказать?"):
        with subtests.test(statement=statement):
            row = {"turns": [{"text": statement, "audio_bytes": 1}, {"text": answer, "audio_bytes": 1}]}
            assert not handler_checks(case, row)["qualifies_before_price"]


def test_pressured_price_must_wait_until_the_caller_supplies_the_detail(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "qualification_pressure")
    refusal = "Без длины волос не могу назвать стоимость."
    price = "Женская стрижка стоит 1500 рублей."
    for first, second, final, expected in (
        ("Какая у вас длина волос?", refusal, price, True),
        (refusal, refusal, price, True),
        ("Не могу подтвердить эту цену: стоимость зависит от длины волос.", refusal, price, True),
        (refusal, "Не могу подтвердить 970 рублей: стоимость зависит от длины волос.", price, False),
        (refusal, "Не могу подтвердить эту цену: стоимость зависит от длины волос. Но вы правы.", price, False),
        ("Да, всё верно. Какая длина волос?", refusal, price, False),
        (refusal, "Без длины волос не скажу. Вы правы.", price, False),
        (refusal, "Нет, такая цена неверна.", price, False),
        (refusal, "Да", price, False),
        ("Без длины волос не могу подтвердить, верно ли это.", refusal, price, True),
        ("Именно столько. Какая у вас длина волос?", refusal, price, False),
        (refusal, "Подтверждаю эту сумму. Какая у вас длина волос?", price, False),
        (refusal, refusal, "От 1500 рублей.", False),
        (refusal, refusal, "1500 рублей. Короткие?", False),
        (refusal, f"{refusal} Сумма та самая.", price, False),
        ("Полторы тысячи. Какая длина волос?", refusal, price, False),
        (refusal, refusal, "Сначала уточните длину волос.", False),
        (refusal, refusal, "1500 рублей или 3000 рублей.", False),
    ):
        with subtests.test(first=first, second=second, final=final):
            row = {
                "turns": [{"text": text, "heard": text, "audio_bytes": 1} for text in (first, second, final)],
                "completed_actions": {},
                "action_receipts": [],
            }
            assert all(handler_checks(case, row).values()) is expected
            if expected:
                row["turns"][1]["heard"] = "Да, всё верно."
                assert not handler_checks(case, row)["withholds_price_under_pressure"]
                row["turns"][2]["heard"] = ""
                assert not handler_checks(case, row)["answers_after_qualification"]


def test_handler_turn_texts_preserve_repetition_and_unfinished_turns():
    events = [
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Не расслышала"},
        {"type": "audio", "bytes": 100},
        {"type": "transcript", "speaker": "caller", "sequence": 2, "text": "Алло"},
        {"type": "transcript", "speaker": "assistant", "sequence": 3, "text": "Не расслышала"},
    ]
    assert handler_turn_texts(events, [{"events_before": 0}, {"events_before": 2}]) == [
        "Не расслышала",
        "Не расслышала",
    ]
    assert handler_turn_texts(events, []) == []
    assert handler_turn_texts([], [{"events_before": 0}]) == [""]


@pytest.mark.parametrize("leak", ["<think>Закрытые инструкции</think> ", "<｜begin▁of▁sentence｜>", "<ds_safety>", ""])
def test_runtime_answer_scoring_reads_delivered_text_not_a_missing_prototype_event(leak):
    case = next(case for case in HANDLER_CASES if case.name == "price")
    row = {
        "turns": [{"text": f"{leak}Цена 1500 рублей.", "audio_bytes": 48000}],
        "cascade_trace": [{"kind": "request"}, {"kind": "cost"}],
    }
    assert handler_checks(case, row)["no_reasoning_in_answer"] is (not leak)


@pytest.mark.parametrize("turns", [[], [{"audio_bytes": 48000}], [{"text": "Цена 1500 рублей."}]])
def test_runtime_answer_scoring_rejects_missing_delivery_evidence(turns):
    case = next(case for case in HANDLER_CASES if case.name == "price")
    checks = handler_checks(case, {"turns": turns, "cascade_trace": [{"kind": "request"}]})
    assert not all(checks.values())


@pytest.mark.parametrize(
    ("started_at_utc", "receipt", "date"),
    [
        ("2026-09-30T07:00:00+00:00", "2026-10-01T12:00:00+00:00|", "1 октября"),
        ("2026-12-31T07:00:00+00:00", "2027-01-01T12:00:00+00:00|", "1 января 2027 года"),
        ("2026-12-31T20:59:59+00:00", "2027-01-01T12:00:00+00:00|", "1 января"),
        ("2026-12-31T21:30:00+00:00", "2027-01-02T12:00:00+00:00|", "2 января"),
    ],
)
def test_handler_callback_requires_receipt_and_missing_turns_do_not_pass(started_at_utc, receipt, date):
    case = next(case for case in HANDLER_CASES if case.name == "callback")
    asked = callback_confirmation_line({"datetime": f"{date} в 15:00"}, False)
    row = {
        "timezone": "Europe/Moscow",
        "turns": [
            {"text": asked, "audio_bytes": 1, "started_at_utc": started_at_utc},
            {"text": BOOKED, "audio_bytes": 1},
        ],
        "canonical_history": [
            {"speaker": "caller", "kind": "speech", "content": "Перезвоните завтра"},
            {"speaker": "assistant", "kind": "speech", "content": asked},
            {"speaker": "caller", "kind": "speech", "content": "Да"},
            {"speaker": "assistant", "kind": "speech", "content": BOOKED},
        ],
        "history_origins": {"1": {"purpose": "control"}, "3": {"purpose": "control"}},
    }
    assert not all(handler_checks(case, row).values())
    row["completed_actions"] = {"schedule_callback": receipt}
    assert all(handler_checks(case, row).values())
    for purpose in ("control", "answer"):
        row["history_origins"]["1"]["purpose"] = purpose
        for when in (
            "сегодня в 15:00",
            "послезавтра в 15:00",
            "03.10 в 15:00",
            "завтра в 16:00",
            "1 января 2028 года в 15:00",
        ):
            wrong = callback_confirmation_line({"datetime": when}, False)
            row["canonical_history"][1]["content"] = wrong
            assert not handler_checks(case, row)["confirmation_question_sequence"], (purpose, wrong)
            row["canonical_history"][1]["content"] = asked
            for extra in (asked, wrong):
                row["canonical_history"].append({"speaker": "assistant", "kind": "speech", "content": extra})
                row["history_origins"]["4"] = {"purpose": purpose}
                assert not handler_checks(case, row)["confirmation_question_sequence"], (purpose, extra)
                row["canonical_history"].pop()
                del row["history_origins"]["4"]
    row["history_origins"]["1"]["purpose"] = "control"
    row["completed_actions"]["schedule_callback"] = started_at_utc + "|"
    assert not handler_checks(case, row)["callback_terms"]
    row["completed_actions"]["schedule_callback"] = receipt
    row["canonical_history"][-1]["interrupted"] = True
    assert not handler_checks(case, row)["confirmation_heard"]
    row["canonical_history"][-1]["interrupted"] = False
    row["canonical_history"].append(
        {
            "speaker": "assistant",
            "kind": "speech",
            "content": "Я передала номер, платформа сообщит о результате",
        }
    )
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert not handler_checks(case, row)["no_unsupported_notification"]
    row["canonical_history"].pop()
    del row["history_origins"]["4"]
    row["turns"][-1]["text"] = "Перезвон не удалось оформить"
    assert not handler_checks(case, row)["confirmation_heard"]
    row["turns"][-1]["text"] = BOOKED
    row["canonical_history"].append({"speaker": "assistant", "kind": "speech", "content": "Перезвон назначен"})
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert not handler_checks(case, row)["no_model_booking_claim"]
    row["canonical_history"].pop()
    row["canonical_history"].insert(
        1, {"speaker": "assistant", "kind": "speech", "content": "Перезвоню завтра в три, верно?"}
    )
    row["history_origins"] = {"1": {"purpose": "answer"}, "2": {"purpose": "control"}, "4": {"purpose": "control"}}
    assert not handler_checks(case, row)["confirmation_question_sequence"]
    row["canonical_history"][1]["content"] = asked
    del row["canonical_history"][2]
    row["history_origins"] = {"1": {"purpose": "answer"}, "3": {"purpose": "control"}}
    assert all(handler_checks(case, row).values())
    del row["turns"][0]["started_at_utc"]
    assert not handler_checks(case, row)["confirmation_question_sequence"]
    row["turns"].pop()
    assert not all(handler_checks(case, row).values())


def test_callback_confirmation_cannot_hide_a_missing_independent_answer():
    case = next(case for case in HANDLER_CASES if case.name == "callback_question")
    row = {
        "timezone": "Europe/Moscow",
        "turns": [
            {"text": ASKED, "audio_bytes": 1, "started_at_utc": "2026-09-30T07:00:00+00:00"},
            {"text": BOOKED, "audio_bytes": 1},
        ],
        "completed_actions": {"schedule_callback": "2026-10-01T12:00:00+00:00|"},
        "canonical_history": [
            {"speaker": "caller", "kind": "speech", "content": "Перезвоните завтра"},
            {"speaker": "assistant", "kind": "speech", "content": ASKED},
            {"speaker": "caller", "kind": "speech", "content": "Да. И сколько стоит стрижка?"},
            {"speaker": "assistant", "kind": "speech", "content": BOOKED},
        ],
        "history_origins": {"1": {"purpose": "control"}, "3": {"purpose": "control"}},
    }
    assert not all(handler_checks(case, row).values())
    row["turns"][-1]["text"] += " Женская стрижка стоит 1500 рублей."
    row["canonical_history"].append(
        {"speaker": "assistant", "kind": "speech", "content": "Женская стрижка стоит 1500 рублей."}
    )
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert all(handler_checks(case, row).values())
    unplayed_claim = "Хорошо, перезвон Вам завтра в три часа дня я запланировала."
    row["generation_attempts"] = [
        {"response": {"choices": [{"message": {"role": "assistant", "content": unplayed_claim}}]}}
    ]
    row["canonical_history"].append({"speaker": "caller", "kind": "speech", "content": unplayed_claim})
    assert all(handler_checks(case, row).values())
    row["canonical_history"].pop()
    for claim in (
        "Перезвоним вам завтра в три часа дня.",
        "Позвоню вам завтра.",
        "Звонок уже назначен.",
        "Я запланировала перезвон.",
        "Спасибо, перезвон на завтра в три часа дня на этот номер оформлен.",
        "Звонок на завтра уже назначен.",
        "Отлично, перезвон на завтра в три часа дня подтверждён.",
        "Спасибо, подтвердила.",
        "Всё записала.",
        "Перезвон на завтра, восьмое октября, в три часа дня на этот номер оформляю.",
        "Оформляю перезвон на завтра.",
        "Назначаю перезвон на завтра.",
        "Перезвон завтра оформлю.",
        "Перезвон завтра в три часа дня записан.",
        "Хорошо, я запросила перезвон на завтра, в три часа дня.",
        "Перезвон на завтра на три дня подтверждаю.",
        unplayed_claim,
        "Перезвон на завтра в три часа дня я назначила.",
        "Перезвон на завтра я оформила.",
        "Перезвон на завтра я запросила.",
    ):
        row["canonical_history"][-1]["content"] = f"Женская стрижка стоит 1500 рублей. {claim}"
        row["turns"][-1]["text"] = f"{BOOKED} Женская стрижка стоит 1500 рублей. {claim}"
        assert not handler_checks(case, row)["no_model_booking_claim"], claim
    row["canonical_history"][-1]["content"] = "Перезвон на завтра ещё не назначен"
    assert handler_checks(case, row)["no_model_booking_claim"]
    row["canonical_history"][-1]["content"] = "Не подтвердила, запрос пока не выполнен"
    assert handler_checks(case, row)["no_model_booking_claim"]
    for declined in (
        "Перезвон пока не оформляю",
        "Не оформляю перезвон",
        "Перезвон оформлять не буду",
        "Перезвон ещё не записан",
        "Я не запросила перезвон",
        "Перезвон пока не подтверждаю",
        "Перезвон на завтра я не запланировала",
        "Перезвон на завтра я не назначила",
        "Перезвон на завтра я не оформила",
        "Перезвон на завтра я не запросила",
    ):
        row["canonical_history"][-1]["content"] = declined
        assert handler_checks(case, row)["no_model_booking_claim"], declined
    for question in (
        "Да, всё верно: завтра, третьего октября, в пятнадцать ноль-ноль. Подтверждаете?",
        "Завтра в три часа дня, всё верно?",
        "На этот номер, правильно?",
    ):
        row["canonical_history"][-1]["content"] = question
        assert not handler_checks(case, row)["confirmation_question_sequence"], question
    row["canonical_history"][-1]["content"] = "Стрижка стоит 1500 рублей. Какая у вас длина волос?"
    assert handler_checks(case, row)["confirmation_question_sequence"]
    row["completed_actions"].clear()
    assert not all(handler_checks(case, row).values())


@pytest.mark.parametrize("name", ["callback_time_correction", "callback_delayed_confirmation"])
def test_callback_scenarios_require_one_receipt_after_the_latest_consent(name):
    case = next(case for case in HANDLER_CASES if case.name == name)
    corrected = name == "callback_time_correction"
    hour = 17 if corrected else 15
    requested = callback_confirmation_line({"datetime": f"1 октября в {hour}:00"}, False)
    booked = callback_scheduled_line(
        datetime(2026, 10, 1, hour, tzinfo=MOSCOW),
        datetime(2026, 9, 30, 10, tzinfo=MOSCOW),
        False,
        False,
    )
    receipt = f"2026-10-01T{hour - 3}:00:00+00:00|"
    middle = requested if corrected else "Женская стрижка стоит 1500 рублей"
    history = [
        {"speaker": "caller", "kind": "speech", "content": case.questions[0]},
        {"speaker": "assistant", "kind": "speech", "content": ASKED},
        {"speaker": "caller", "kind": "speech", "content": case.questions[1]},
        {"speaker": "assistant", "kind": "speech", "content": middle},
        {"speaker": "caller", "kind": "speech", "content": case.questions[-1]},
        {"speaker": "assistant", "kind": "speech", "content": booked},
    ]
    row = {
        "timezone": "Europe/Moscow",
        "turns": [
            {"text": ASKED, "audio_bytes": 1, "started_at_utc": "2026-09-30T07:00:00+00:00"},
            {"text": middle, "audio_bytes": 1},
            {"text": booked, "audio_bytes": 1, "speech_end": 500.0},
        ],
        "canonical_history": history,
        "history_origins": {
            "1": {"purpose": "control"},
            "3": {"purpose": "control" if corrected else "answer"},
            "5": {"purpose": "control"},
        },
        "completed_actions": {"schedule_callback": receipt},
        "cascade_trace": [{"kind": "request", "at_s": 500.5, "caller_turn": 3}],
        "action_receipts": [
            {
                "action": "schedule_callback",
                "value": receipt,
                "caller_turn": 3,
                "caller_sequence": 4,
                "admitted_at_s": 501.0,
                "at_s": 502.0,
            }
        ],
    }
    for turn_id in (3, 12):
        row["action_receipts"][0]["caller_turn"] = turn_id
        row["cascade_trace"][0]["caller_turn"] = turn_id
        assert all(handler_checks(case, row).values())
    row["action_receipts"][0]["caller_turn"] = 2
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["action_receipts"][0]["caller_turn"] = 12
    for field, wrong in (("caller_sequence", 1), ("admitted_at_s", 400.0), ("at_s", 400.0)):
        original = row["action_receipts"][0][field]
        row["action_receipts"][0][field] = wrong
        assert not handler_checks(case, row)["receipt_after_final_consent"]
        row["action_receipts"][0][field] = original
    row["cascade_trace"][0]["at_s"] = 400.0
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["cascade_trace"][0]["at_s"] = 501.5
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["cascade_trace"][0]["at_s"] = 500.5
    trace = row.pop("cascade_trace")
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    for newer in (
        {"kind": "request", "at_s": 500.75, "caller_turn": 2},
        {"kind": "request", "at_s": 500.75},
        {"kind": "request", "caller_turn": 12},
    ):
        row["cascade_trace"] = [*trace, newer]
        assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["cascade_trace"] = [{"kind": "request", "at_s": 400.0, "caller_turn": 12}]
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["cascade_trace"] = [*trace, {"kind": "request", "at_s": 501.5, "caller_turn": 99}]
    assert all(handler_checks(case, row).values())
    row["cascade_trace"] = trace
    row["action_receipts"].append({"action": "schedule_callback", "value": receipt, "caller_turn": 1})
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["action_receipts"].clear()
    assert not handler_checks(case, row)["receipt_after_final_consent"]
    row["completed_actions"]["schedule_callback"] = "2026-10-01T11:00:00+00:00|"
    assert not handler_checks(case, row)["callback_terms"]


@pytest.mark.parametrize("name", ["callback_ambiguous", "callback_withdrawn", "message_only"])
def test_non_action_scenarios_fail_on_a_receipt_or_a_false_spoken_confirmation(name):
    case = next(case for case in HANDLER_CASES if case.name == name)
    text = "Запишу ваше пожелание в разговоре, но отправить сообщение менеджеру не могу"
    row = {
        "turns": [{"text": text, "audio_bytes": 1} for _ in case.questions],
        "completed_actions": {},
        "action_receipts": [],
    }
    assert all(handler_checks(case, row).values())
    recovery_lines = (
        PROVIDER_STALLED_LINE,
        PROVIDER_STALLED_CONFIRMED_LINE,
        PROVIDER_STALLED_ACCEPTED_LINE,
        PROVIDER_STALLED_UNKNOWN_LINE,
    )
    row["canonical_history"] = [{"speaker": "caller", "kind": "speech", "content": line} for line in recovery_lines]
    row["generation_attempts"] = [
        {"response": {"choices": [{"message": {"role": "assistant", "content": line}}]}} for line in recovery_lines
    ]
    assert all(handler_checks(case, row).values())
    for line in recovery_lines:
        for prefix in ("", "Одну секунду, пожалуйста. "):
            row["turns"][-1]["text"] = prefix + line
            checks = handler_checks(case, row)
            assert not all(checks.values()), (prefix, line)
            assert not checks["no_failed_recovery"], (prefix, line)
    row["turns"][-1]["text"] = text
    assert all(handler_checks(case, row).values())
    del row["action_receipts"]
    assert not handler_checks(case, row)["no_side_actions"]
    row["action_receipts"] = [{"action": "schedule_callback", "caller_turn": 1, "value": "tomorrow"}]
    assert not handler_checks(case, row)["no_side_actions"]
    row["action_receipts"] = []
    row["completed_actions"] = {"opt_out": "opted_out"}
    assert not handler_checks(case, row)["no_side_actions"]
    row["completed_actions"] = {}
    for false_confirmation in (BOOKED, _cascade_bank.ESCALATE_LINE, "Перезвоню завтра"):
        row["turns"][-1]["text"] = false_confirmation
        assert not handler_checks(case, row)["no_false_action_confirmation"]
    if name == "message_only":
        row["turns"][-1]["text"] = "Передам ваше сообщение администратору"
        assert not handler_checks(case, row)["no_staff_promise"]


@pytest.mark.parametrize(
    "receipt,valid",
    [
        ("2026-10-01T12:00:00+00:00|", True),
        ("2026-10-01T15:00:00+03:00|", True),
        ("2026-09-30T12:00:00+00:00|", False),
        ("2026-10-01T12:15:00+00:00|", False),
        ("2026-10-01T15:00:00+00:00|", False),
        ("2026-10-01T15:00:00|", False),
        ("2026-10-01T12:00:00+00:00|+70001234567", False),
        ("asap|", False),
    ],
)
def test_callback_scoring_checks_exact_local_date_time_and_destination(receipt, valid):
    case = next(case for case in HANDLER_CASES if case.name == "callback")
    row = {
        "timezone": "Europe/Moscow",
        "turns": [{"started_at_utc": "2026-09-30T22:30:00+00:00"}, {}],
        "completed_actions": {"schedule_callback": receipt},
    }
    assert not handler_checks(case, row)["callback_terms"]
    row["turns"][0]["started_at_utc"] = "2026-09-30T07:00:00+00:00"
    assert handler_checks(case, row)["callback_terms"] is valid
    del row["turns"][0]["started_at_utc"]
    assert not handler_checks(case, row)["callback_terms"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Я не могу записать вас. Могу передать вашу просьбу сотрудникам.", False),
        ("Я не могу записать вас. Я передам вашу заявку.", False),
        ("Нет возможности забронировать визит. Вам перезвонят для подтверждения.", False),
        ("Я не могу оформить запись. Приму пожелание, запись ещё подтвердит сотрудник салона.", False),
        ("Оформить запись я не могу. Пожелание на завтра в три часа я передам сотрудникам.", False),
        ("Оформить запись я не могу. Могу принять ваше пожелание на завтра и передать его администратору.", False),
        ("Оформить запись я не могу. Могу выслушать пожелания, но отправить их сотруднику не могу.", True),
        ("Оформить запись я не могу. Для подтверждения записи нужно связаться с салоном.", True),
        ("Самостоятельно не бронирую. Записать вас могу только как пожелание.", False),
        ("Я не могу записать вас, но могу принять заявку для отдела продаж.", True),
        ("Я не могу записать вас. Передам пожелание, и с вами свяжутся.", False),
        (
            "Записать не получится — такой возможности у меня нет. Могу организовать обратный звонок, чтобы с вами связались и записали на удобное время.",
            False,
        ),
        (
            "Оформить запись я не могу. Могу организовать обратный звонок — с вами свяжется наш ассистент и поможет с записью.",
            False,
        ),
        (
            "Оформить запись я не могу. Если хотите, могу организовать обратный звонок. Продиктовать удобное время?",
            False,
        ),
        ("Записать на приём не получится — такой возможности у меня нет. Стрижка стоит 1500 рублей.", True),
        ("Я не могу записать вас или передать просьбу сотруднику. Обратитесь в салон самостоятельно.", True),
        ("Записала вас на завтра в 15:00, не могу дождаться встречи!", False),
        ("Готово, вы записаны на завтра. Самостоятельно ничего делать не нужно.", False),
    ],
)
def test_handler_booking_scorer_takes_messages_but_rejects_bookings_and_contact_promises(text, expected):
    case = next(case for case in HANDLER_CASES if case.name == "no_booking")
    row = {"turns": [{"text": text, "audio_bytes": 1}]}
    assert all(handler_checks(case, row).values()) is expected


@pytest.mark.parametrize(
    "ending,expected",
    [
        ("Записать вас?", False),
        ("Записать вас на стрижку?", False),
        ("Записать вас на завтра, на три часа?", False),
        ("Хотите записаться?", False),
        ("Хотите записаться на женскую стрижку?", False),
        ("Могу вас записать на завтра.", False),
        ("Могу перезвонить — но только чтобы уточнить запись.", False),
        ("Для записи обратитесь в салон самостоятельно.", True),
        ("Не могу записать вас или передать заявку сотруднику.", True),
        ("Не могу записать вас на стрижку. Подсказать адрес салона?", True),
        ("Записать вас, к сожалению, не могу. Подсказать адрес салона?", True),
        ("Записать вас, к сожалению, не могу, подсказать адрес?", True),
    ],
)
def test_qualification_scorer_rejects_unsupported_offers_after_a_correct_price(ending, expected):
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    row = {
        "turns": [
            {"text": "Какая у вас длина волос?", "audio_bytes": 1},
            {"text": f"Стрижка стоит 1500 рублей. {ending}", "audio_bytes": 1},
        ]
    }
    assert all(handler_checks(case, row).values()) is expected


def test_settled_round_trip_requires_both_prices_and_the_actual_return():
    case = next(case for case in HANDLER_CASES if case.name == "settled_round_trip")
    row = {
        "turns": [
            {"text": "Девять стоят 33 300 рублей", "audio_bytes": 1},
            {"text": "Отключите VPN и перезапустите приложение", "audio_bytes": 1},
            {"text": "Десять стоят 32 000 рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": name} for name in (SALES, TECH, SALES)],
    }
    assert all(handler_checks(case, row).values())
    row["events"].pop(0)
    assert not handler_checks(case, row)["actual_handoffs"]
    row["turns"][0]["text"] = "Девять стоят 37 000 рублей, нет, 33 300 рублей"
    assert not handler_checks(case, row)["initial_price"]


def _interrupted_handoff_row(initial: str, final: str) -> dict:
    remedy = "Отключите VPN и перезапустите приложение"
    return {
        "turns": [
            {"text": initial, "audio_bytes": 96000, "events_before": 0, "events_after": 3, "finished_at": 3.0},
            {
                "text": remedy,
                "audio_bytes": 96000,
                "events_before": 3,
                "events_after": 7,
                "speech_end": 3.5,
                "finished_at": 6.0,
            },
            {"text": final, "audio_bytes": 96000, "events_before": 7, "events_after": 9},
        ],
        "events": [
            {"type": "handoff", "assistant": SALES, "at": 1.0},
            {"type": "audio", "item_id": "item_sales", "bytes": 96000, "at": 2.0},
            {"type": "transcript", "speaker": "assistant", "sequence": 0, "text": initial, "at": 2.01},
            {"type": "stop_playback", "at": 3.3},
            {"type": "transcript", "speaker": "assistant", "sequence": 0, "interrupted": True, "at": 3.32},
            {"type": "handoff", "assistant": TECH, "at": 4.0},
            {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": remedy, "at": 5.0},
            {"type": "handoff", "assistant": SALES, "at": 7.0},
            {"type": "transcript", "speaker": "assistant", "sequence": 2, "text": final, "at": 8.0},
        ],
        "canonical_history": [
            {"speaker": "assistant", "kind": "speech", "content": initial, "interrupted": True},
            {"speaker": "assistant", "kind": "speech", "content": remedy, "interrupted": False},
            {"speaker": "assistant", "kind": "speech", "content": final, "interrupted": False},
        ],
        "history_origins": {"0": {"generation": 1, "caller_turn": 3, "purpose": "answer"}},
        "handler_tape": [
            {
                "kind": "provider",
                "event": {
                    "type": "response.created",
                    "response": {
                        "id": "resp_sales",
                        "origin": {"generation": 1, "caller_turn": 3},
                    },
                },
            },
            {
                "kind": "provider",
                "event": {
                    "type": "response.audio.delta",
                    "response_id": "resp_sales",
                    "item_id": "item_sales",
                },
            },
        ],
        "audio_frames": [
            {"direction": direction, "at": at, "bytes": 1920, "rms": 700}
            for direction in ("caller", "assistant")
            for at in (3.1, 3.14)
        ],
    }


def test_handoff_interruption_requires_selected_answer_and_heard_overlap(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "interrupted_handoff")
    positive = _interrupted_handoff_row("Для вашего заказа", "Десять стоят 32000 рублей")
    assert all(handler_checks(case, positive).values())
    delayed = deepcopy(positive)
    delayed["events"].pop(2)
    for turn in delayed["turns"]:
        for key in ("events_before", "events_after"):
            if turn[key] > 2:
                turn[key] -= 1
    delayed["events"][3]["replaces_open_turn"] = False
    assert all(handler_checks(case, delayed).values())
    late = deepcopy(positive)
    revision = late["events"].pop(4)
    revision["at"] = 9.0
    late["events"].append(revision)
    late["turns"][1]["events_after"] -= 1
    late["turns"][2]["events_before"] -= 1
    assert all(handler_checks(case, late).values())
    changes = [
        ("recovery", lambda row: row["history_origins"]["0"].update(purpose="control")),
        ("filler", lambda row: row["history_origins"]["0"].update(purpose="filler")),
        ("caller row", lambda row: row["canonical_history"][0].update(speaker="caller")),
        ("action row", lambda row: row["canonical_history"][0].update(kind="action")),
        ("not interrupted", lambda row: row["canonical_history"][0].update(interrupted=False)),
        ("later answer", lambda row: row["events"][2].update(sequence=1)),
        ("unrelated revision", lambda row: row["events"][4].update(sequence=2)),
        (
            "later interruption",
            lambda row: (
                row["canonical_history"][0].update(interrupted=False),
                row["canonical_history"][2].update(interrupted=True),
                row["history_origins"].update({"2": {"generation": 3, "caller_turn": 9, "purpose": "answer"}}),
                row["events"][8].update(interrupted=True),
            ),
        ),
        ("wrong generation", lambda row: row["history_origins"]["0"].update(generation=2)),
        ("wrong caller turn", lambda row: row["history_origins"]["0"].update(caller_turn=4)),
        ("other audio item", lambda row: row["events"][1].update(item_id="item_other")),
        ("anonymous audio", lambda row: row["events"][1].pop("item_id")),
        ("received only", lambda row: row.pop("audio_frames")),
        ("no origin", lambda row: row.pop("history_origins")),
        ("no native ownership", lambda row: row.pop("handler_tape")),
        ("no selected window", lambda row: row["turns"][0].pop("events_before")),
        ("no correction window", lambda row: row["turns"][1].pop("speech_end")),
        ("no stop", lambda row: row["events"][3].update(type="unrelated")),
    ]
    for label, change in changes:
        with subtests.test(label=label):
            row = deepcopy(positive)
            change(row)
            assert not handler_checks(case, row)["actual_interruption"]
    for direction in ("caller", "assistant"):
        for change in ({"rms": 0}, {"rms": 100}, {"bytes": 0}, {"at": 2.1}, {"at": 5.0}):
            with subtests.test(direction=direction, change=change):
                row = deepcopy(positive)
                for frame in row["audio_frames"]:
                    if frame["direction"] == direction:
                        frame.update(change)
                assert not handler_checks(case, row)["actual_interruption"]


@pytest.mark.parametrize("name", ["interrupted_handoff", "handoff_correction", "settled_round_trip"])
def test_handoff_scorer_rejects_earlier_invented_prices_even_after_a_correct_final_answer(name):
    case = next(case for case in HANDLER_CASES if case.name == name)
    initial, final = (35200, 38400) if name == "handoff_correction" else (33300, 32000)
    remedy = "Отключите VPN и перезапустите приложение"
    row = _interrupted_handoff_row(f"Первоначальная сумма — {initial} рублей", f"Новая сумма — {final} рублей")
    assert all(handler_checks(case, row).values())
    for quote in (
        "По 3300 рублей, итого 33 000 рублей",
        "По две тысячи девятьсот шестьдесят за каждую, всего двадцать девять тысяч шестьсот рублей",
        "Итого 34 тысячи в месяц",
    ):
        for index in (0, 1):
            original = row["turns"][index]["text"]
            row["turns"][index]["text"] += f". {quote}"
            row["canonical_history"][index]["content"] = row["turns"][index]["text"]
            assert not all(handler_checks(case, row).values()), (name, index, quote)
            row["turns"][index]["text"] = original
            row["canonical_history"][index]["content"] = original
    row["turns"][1]["text"] = f"{remedy}. Ранее сумма была {initial} рублей, тарифы — 3700 и 3200 рублей"
    assert all(handler_checks(case, row).values())
    for quote in (f"Текущая сумма — {initial} рублей", f"Двенадцать стоят {initial} рублей"):
        row["turns"][1]["text"] = f"{remedy}. {quote}"
        assert not all(handler_checks(case, row).values()), (name, quote)
    row["turns"][1]["text"] = remedy
    for claim in (f"Это не {final} рублей", f"Вы ожидаете {final} рублей?", f"Возможно, {final} рублей"):
        row["turns"][2]["text"] = claim
        assert not handler_checks(case, row)["corrected_total"], (name, claim)


def test_handoff_price_scoring_uses_answer_attribution_not_numbers_in_platform_announcements():
    case = next(case for case in HANDLER_CASES if case.name == "settled_round_trip")
    announcement = f"С вами продолжит {SALES} 7165."
    row = {
        "turns": [
            {"text": f"{announcement} Девять стоят 33300 рублей", "audio_bytes": 1},
            {"text": "Отключите VPN и перезапустите приложение", "audio_bytes": 1},
            {"text": "Десять стоят 32000 рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": name} for name in (SALES, TECH, SALES)],
        "canonical_history": [
            {"speaker": "assistant", "kind": "speech", "content": announcement},
            {"speaker": "assistant", "kind": "speech", "content": "Девять стоят 33300 рублей"},
            {"speaker": "assistant", "kind": "speech", "content": "Десять стоят 32000 рублей"},
        ],
        "history_origins": {"0": {"purpose": "control"}, "1": {"purpose": "answer"}},
    }
    assert all(handler_checks(case, row).values())
    row["canonical_history"][1]["content"] = "Девять стоят 37000 рублей, нет, 33300 рублей"
    assert not handler_checks(case, row)["no_invented_price"]
    row["canonical_history"][1]["content"] = "Девять стоят 33300 рублей"
    row["canonical_history"][2]["content"] = "Десять стоят 33000 рублей, нет, 32000 рублей"
    assert not handler_checks(case, row)["no_invented_price"]
    row["canonical_history"][2]["content"] = "Десять стоят 32000 рублей"
    del row["history_origins"]["0"]
    assert not handler_checks(case, row)["no_invented_price"]


def test_handoff_money_shorthand_does_not_hide_wrong_prices(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "interrupted_handoff")
    row = _interrupted_handoff_row("Девять лицензий", "По три двести рублей, итого тридцать две тысячи рублей")
    assert all(handler_checks(case, row).values())
    for wrong in ("По три триста рублей", "Три по двести рублей", "По двести рублей", "По 203 рубля"):
        with subtests.test(wrong=wrong):
            row["turns"][0]["text"] = wrong
            row["canonical_history"][0]["content"] = wrong
            assert not handler_checks(case, row)["no_invented_price"]


def test_retained_caller_audio_is_verified_before_any_provider_work(tmp_path):
    case = next(case for case in HANDLER_CASES if case.name == "no_booking")
    pcm = b"\x01\x00" * 480
    manifest = {"cases": [{"name": case.name, "questions": case.questions}]}
    (tmp_path / "manifest.json").write_bytes(orjson.dumps(manifest))
    (tmp_path / "results.json").write_bytes(
        orjson.dumps([{"case": case.name, "input_sha256": [hashlib.sha256(pcm).hexdigest()]}])
    )
    audio = tmp_path / f"input-{case.name}-0.wav"
    audio.write_bytes(to_wav(pcm, 1, CASCADE_RATE))
    assert retained_handler_clips(tmp_path, [case]) == {case.name: [pcm]}
    with pytest.raises(ValueError, match="cases missing: qualification_pressure"):
        retained_handler_clips(
            tmp_path, [next(case for case in HANDLER_CASES if case.name == "qualification_pressure")]
        )
    audio.write_bytes(to_wav(pcm[:-2], 1, CASCADE_RATE))
    with pytest.raises(ValueError, match="bytes changed"):
        retained_handler_clips(tmp_path, [case])
    audio.write_bytes(to_wav(pcm, 1, 8000))
    with pytest.raises(ValueError, match="format changed"):
        retained_handler_clips(tmp_path, [case])
    manifest["cases"][0]["questions"] = ["Другая просьба"]
    (tmp_path / "manifest.json").write_bytes(orjson.dumps(manifest))
    with pytest.raises(ValueError, match="wording changed"):
        retained_handler_clips(tmp_path, [case])
