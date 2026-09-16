import asyncio
import base64
import inspect
import json
import time
from copy import deepcopy
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from tests.manual import _gemini_caller as caller
from tests.manual import check_data_capture as capture
from tests.manual import probe_realtime_caller as shared


class Socket:
    def __init__(self, messages):
        self.incoming = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(message)
        self.on_send = None
        self.close_code = 1000
        self.close_reason = "fixture close"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def recv(self):
        return json.dumps({"setupComplete": {}})

    async def __aiter__(self):
        while True:
            message = await self.incoming.get()
            if isinstance(message, Exception):
                raise message
            if message is None:
                return
            yield json.dumps(message)
            self.incoming.task_done()

    async def send(self, raw):
        message = json.loads(raw)
        if self.on_send is not None:
            result = self.on_send(message)
            if inspect.isawaitable(result):
                await result


def audio_message(pcm, complete):
    return {
        "serverContent": {
            "modelTurn": {"parts": [{"inlineData": {"data": base64.b64encode(pcm).decode()}}]},
            "outputTranscription": {"text": "Завтра после обеда"},
            "turnComplete": complete,
        }
    }


def frames(pcm):
    return [
        pcm[offset : offset + caller.FRAME_BYTES].ljust(caller.FRAME_BYTES, b"\x00")
        for offset in range(0, len(pcm), caller.FRAME_BYTES)
    ]


SILENCE = [b"\x00" * caller.FRAME_BYTES] * int(caller.TRAILING_SILENCE_S * 1000 / caller.FRAME_MS)


async def bridge_audio(monkeypatch, messages, telephony, expected, after_first_audio):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}])
    gemini = Socket(messages)
    forwarded = []
    degraded = []
    ticks = 0
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        nonlocal ticks
        ticks += 1
        if ticks == 400:
            assistant.incoming.put_nowait({"type": "call_ended"})
        await real_sleep(0)

    async def greeting_finished(*_args):
        await gemini.incoming.join()

    def receive_audio(message):
        if message.get("type") != "audio":
            return
        forwarded.append(base64.b64decode(message["audio"]))
        if len(forwarded) == 1:
            for response in after_first_audio:
                gemini.incoming.put_nowait(response)
        if len(forwarded) == len(expected):
            assistant.incoming.put_nowait({"type": "call_ended"})

    def degrade(pcm, snr_db):
        degraded.append((pcm, snr_db))
        return pcm

    assistant.on_send = receive_audio
    monkeypatch.setattr(
        caller.websockets, "connect", lambda url, **_kwargs: gemini if "googleapis" in url else assistant
    )
    monkeypatch.setattr(caller, "_telephony_degrade", degrade)
    monkeypatch.setattr(caller, "_wait_quiet", greeting_finished)
    monkeypatch.setattr(caller.asyncio, "sleep", fast_sleep)

    run = await asyncio.wait_for(
        caller._bridge({"Authorization": "Bearer test"}, "test", "test", "test", telephony, 12), 2
    )
    assert run.caller_model == "test"

    assert run.error is None
    assert "caller: Завтра после обеда" in run.conv.dialogue
    assert forwarded == expected
    return degraded


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
@pytest.mark.parametrize(
    "size", [80, caller.FRAME_BYTES, caller.FRAME_BYTES * 2 + 80], ids=["partial", "full", "several"]
)
def test_a_turn_completed_before_the_greeting_drains_with_trailing_silence(monkeypatch, telephony, size):
    pcm = b"\x01\x02" * (size // 2)
    degraded = asyncio.run(bridge_audio(monkeypatch, [audio_message(pcm, True)], telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
@pytest.mark.parametrize("second_arrival", ["before_drain", "during_drain"])
def test_each_queued_turn_keeps_its_audio_and_trailing_silence(monkeypatch, telephony, second_arrival):
    first = b"\x01\x02" * (caller.FRAME_BYTES + 40)
    second = b"\x03\x04" * (caller.FRAME_BYTES // 2 + 40)
    messages = [audio_message(first, True)]
    following = [audio_message(second, True)]
    if second_arrival == "before_drain":
        messages += following
        following = []
    degraded = asyncio.run(
        bridge_audio(monkeypatch, messages, telephony, frames(first) + SILENCE + frames(second) + SILENCE, following)
    )
    assert degraded == ([(first, 12), (second, 12)] if telephony else [])


def test_web_audio_streams_before_completion_and_reassembles_split_frames(monkeypatch):
    first = b"\x01\x02" * (caller.FRAME_BYTES // 2 + 40)
    rest = b"\x03\x04" * (caller.FRAME_BYTES // 2)
    degraded = asyncio.run(
        bridge_audio(
            monkeypatch,
            [audio_message(first, False)],
            False,
            frames(first + rest) + SILENCE,
            [audio_message(rest, True)],
        )
    )
    assert degraded == []


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
def test_split_audio_and_a_separate_completion_stay_one_turn(monkeypatch, telephony):
    pcm = b"\x01\x02" * (caller.FRAME_BYTES + 40)
    messages = [
        audio_message(pcm[:80], False),
        audio_message(pcm[80 : caller.FRAME_BYTES], False),
        audio_message(pcm[caller.FRAME_BYTES :], False),
        {"serverContent": {"turnComplete": True}},
    ]
    degraded = asyncio.run(bridge_audio(monkeypatch, messages, telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
def test_an_empty_completion_does_not_add_silence_to_the_next_turn(monkeypatch, telephony):
    pcm = b"\x01\x02" * 40
    messages = [{"serverContent": {"turnComplete": True}}, audio_message(pcm, True)]
    degraded = asyncio.run(bridge_audio(monkeypatch, messages, telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


async def observed_bridge(monkeypatch, assistant_messages, gemini_messages, on_send):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}, *assistant_messages])
    gemini = Socket(gemini_messages)
    sent = []
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        await real_sleep(0)

    async def quiet(*_args):
        await real_sleep(0)
        return True

    async def observe_send(message):
        sent.append(message)
        result = on_send(message, gemini)
        if inspect.isawaitable(result):
            await result

    assistant.on_send = observe_send
    monkeypatch.setattr(
        caller.websockets,
        "connect",
        lambda url, **_kwargs: gemini if "googleapis" in url else assistant,
    )
    monkeypatch.setattr(caller, "_wait_quiet", quiet)
    monkeypatch.setattr(caller.asyncio, "sleep", fast_sleep)
    run = await asyncio.wait_for(
        caller._bridge(
            {"Authorization": "Bearer test"},
            "test",
            "unchanged goal",
            "test",
            False,
            None,
        ),
        2,
    )
    assert not any(
        task.get_name() in {"assistant_receiver", "caller_receiver", "caller_keepalive", "caller_drain"}
        for task in asyncio.all_tasks()
    )
    return run, sent


def test_termination_source_and_pending_audio_are_observed_not_inferred(monkeypatch):
    hangup = {"toolCall": {"functionCalls": [{"id": "hangup-1", "name": "hang_up", "args": {}}]}}
    variants = [
        ([], [audio_message(b"\x01\x02" * 20, True), hangup], "caller_hang_up", None),
        ([{"type": "call_ended", "reason": "assistant_request"}], [], "server_end", None),
        ([{"type": "error", "message": "assistant failed"}], [], "server_error", "assistant failed"),
        ([], [None], "task_closed", "caller_receiver"),
        ([], [RuntimeError("caller transport failed")], "task_failure", "caller transport failed"),
    ]
    for assistant, gemini, kind, error in variants:
        with monkeypatch.context() as patch:
            run, sent = asyncio.run(observed_bridge(patch, assistant, gemini, lambda *_args: None))
        assert run.termination["type"] == kind
        assert any(event is run.termination for event in run.events)
        assert (run.error is None) == (error is None)
        if error:
            assert error in run.error
        if kind == "caller_hang_up":
            assert run.termination["call"]["id"] == "hangup-1"
            assert run.termination["queued_audio_chunks"] == 1
        if kind == "server_end":
            assert run.termination["reason"] == "assistant_request"
        if kind == "task_closed":
            assert run.termination["close_code"] == 1000
        assert {"type": "end"} in sent


def test_late_sequence_amendment_updates_its_original_row_but_keeps_raw_claims(monkeypatch):
    messages = [
        {"type": "transcript", "speaker": "assistant", "sequence": 4, "text": "Старая цена"},
        {"type": "transcript", "speaker": "user", "sequence": 5, "text": "Вопрос клиента"},
        {"type": "transcript", "speaker": "assistant", "sequence": 6, "text": "Новый ответ"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 4,
            "replaces_open_turn": True,
            "text": "Исправленная цена",
        },
        {"type": "call_ended", "reason": "assistant_request"},
    ]
    run, _ = asyncio.run(observed_bridge(monkeypatch, messages, [], lambda *_args: None))
    assert [event["sequence"] for event in run.transcript_events] == [4, 5, 6, 4]
    assert run.transcript_events[0]["text"] == "Старая цена"
    assert run.conv.dialogue.splitlines() == ["assistant: Исправленная цена", "assistant: Новый ответ"]
    assert run.conv.assistant_text == "Исправленная цена Новый ответ"
    assert run.conv.audio_bytes == len(b"greeting")


def test_drain_failure_and_failure_during_cancellation_are_not_swallowed(monkeypatch):
    async def fail_audio(during_cleanup, message, gemini):
        if message.get("type") != "audio":
            return
        if during_cleanup:
            gemini.incoming.put_nowait({"toolCall": {"functionCalls": [{"id": "done", "name": "hang_up"}]}})
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("drain failed during cancellation") from None
        raise RuntimeError("drain transport failed")

    for during_cleanup in (False, True):
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(
                observed_bridge(
                    patch, [], [audio_message(b"\x01\x02" * 1000, True)], partial(fail_audio, during_cleanup)
                )
            )
        assert "drain" in run.error
        assert any(event["type"] == "task_failure" and event["task"] == "caller_drain" for event in run.events)
        assert run.termination["type"] == ("caller_hang_up" if during_cleanup else "task_failure")
        assert run.termination["stream_audio_bytes"] > 0


def test_gemini_input_is_paced_and_cleared_before_unheard_audio_reaches_the_caller(monkeypatch):
    async def run():
        pcm = b"\x10\x10" * caller.FRAME_BYTES * 10
        assistant = Socket([{"type": "audio", "audio": base64.b64encode(pcm).decode()}])
        gemini = Socket([])
        heard = []

        def receive(message):
            audio = message.get("realtimeInput", {}).get("audio")
            if audio is None:
                return
            frame = base64.b64decode(audio["data"])
            if not heard and caller.pcm16_rms(frame) <= 1:
                return
            heard.append((time.monotonic(), frame))
            if len(heard) == 1:
                assistant.incoming.put_nowait({"type": "stop_playback"})
            elif caller.pcm16_rms(frame) <= 1:
                assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request"})

        gemini.on_send = receive
        monkeypatch.setattr(
            caller.websockets, "connect", lambda url, **_kwargs: gemini if "googleapis" in url else assistant
        )
        monkeypatch.setattr(caller, "_wait_quiet", AsyncMock())
        before = asyncio.all_tasks()
        result = await asyncio.wait_for(
            caller._bridge({"Authorization": "Bearer test"}, "test", "test", "test", False, None), 4
        )
        assert result.error is None
        assert len(heard) >= 2
        assert all(len(frame) == caller.GEMINI_IN_RATE * 2 * caller.FRAME_MS // 1000 for _, frame in heard)
        assert heard[1][0] - heard[0][0] >= caller.FRAME_MS / 1000 * 0.75
        assert all(caller.pcm16_rms(frame) <= 1 for _, frame in heard[1:])
        cleared = next(event for event in result.events if event["type"] == "stop_playback")
        assert cleared["discarded_audio_bytes"] == len(pcm) - caller.FRAME_BYTES
        assert result.assistant_audio_pcm.startswith(pcm[: caller.FRAME_BYTES])
        assert not asyncio.all_tasks() - before

    asyncio.run(run())


def test_gemini_usage_is_retained_without_inventing_a_price(monkeypatch):
    usage = {"promptTokenCount": 12, "responseTokenCount": 24, "totalTokenCount": 36}
    run, _ = asyncio.run(
        observed_bridge(
            monkeypatch,
            [],
            [{"usageMetadata": usage}, {"toolCall": {"functionCalls": [{"name": "hang_up"}]}}],
            lambda *_args: None,
        )
    )
    assert run.caller_usage == [usage]
    assert run.caller_usd is None


@pytest.fixture
def callback_capture():
    transcripts = [
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 2,
            "text": "Хорошо, запишу номер. Повторяю: восемь-ноль-ноль-ноль, девять-пять-три, ноль-ноль-девять-восемь. "
            "Подтвердите, пожалуйста, что это верный номер.",
        },
        {
            "type": "transcript",
            "speaker": "user",
            "sequence": 3,
            "text": "да номер правильный жду звонка в ближайшее время",
        },
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 5,
            "text": "Готово, перезвоним на продиктованный номер в ближайшие минуты.",
        },
        {"type": "transcript", "speaker": "user", "sequence": 6, "text": "спасибо жду до свидания"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 7,
            "text": "хорошо, я передала информацию, вам перезвонят как можно скорее. До свидания.",
        },
    ]
    hangup = {
        "type": "caller_hang_up",
        "call": {"name": "hang_up", "args": {}, "id": "fc_7453169344354345265"},
        "at": 3940973.012896625,
        "queued_audio_chunks": 0,
        "buffered_audio_bytes": 0,
        "stream_audio_bytes": 0,
    }
    run = shared.BridgeRun(
        conv=caller.ConvResult(
            dialogue="\n".join(f"{event['speaker']}: {event['text']}" for event in transcripts),
            assistant_text=" ".join(event["text"] for event in transcripts if event["speaker"] == "assistant"),
            tools=[],
            notices=["Перезвон на +375009530098 10.09 в 14:39 — в тестовом звонке не создаётся."],
        ),
        termination=hangup,
        events=[
            hangup,
            {"type": "task_cancelled", "task": "caller_drain", "at": 3940973.013246083},
            {"type": "client_end_sent", "at": 3940973.013373333},
            {
                "type": "server_end",
                "reason": "client_end",
                "frame": {"type": "call_ended", "reason": "client_end", "compensations": {"response_owed": 1}},
                "at": 3940973.016014375,
            },
        ],
        transcript_events=transcripts,
    )
    case = next(case for case in capture.CASES if case.name == "phone-plain")
    now = datetime(2026, 9, 10, 14, 33, 38, tzinfo=ZoneInfo("Europe/Moscow"))
    return case, run, now


def test_capture_accepts_callback_with_normal_hangup_and_cleanup(callback_capture):
    case, run, now = callback_capture
    for reason in ("client_end", "assistant_request"):
        terminal = run.events[-1]
        terminal["reason"] = terminal["frame"]["reason"] = reason
        terminal["frame"]["compensations"].update(opt_out=0, callback_cancelled=0)
        assert asyncio.run(capture.score_case(case, run, now)) == []
        terminal["frame"]["compensations"] = {}
        assert asyncio.run(capture.score_case(case, run, now)) == []


def test_capture_rejects_adverse_actions_despite_an_earlier_successful_notice(callback_capture):
    case, successful, now = callback_capture
    assert asyncio.run(capture.score_case(case, successful, now)) == []
    for action in ("opt_out", "callback_cancelled"):
        for source in ("first", "later", "termination_only"):
            run = deepcopy(successful)
            terminal = run.events[-1]
            terminal["reason"] = terminal["frame"]["reason"] = "assistant_request"
            terminal["frame"]["compensations"] = {"fragment_continuation": 1, action: 1}
            if source != "later":
                run.termination = terminal
                run.events = [terminal, *run.events[:-1]] if source == "first" else []
            before = deepcopy(run)
            assert asyncio.run(capture.score_case(case, run, now)) == [f"unexpected action: {action}"], source
            assert run == before


def test_capture_rejects_late_failures_without_the_bridge_error_shortcut(callback_capture):
    case, successful, now = callback_capture
    failures = [
        {"type": "server_error", "frame": {"type": "error", "message": "Ошибка соединения"}},
        {"type": "task_failure", "task": "caller_drain", "error": "drain failed during cancellation"},
        {"type": "task_closed", "task": "caller_receiver", "close_code": 1000, "close_reason": ""},
        {"type": "setup_failure", "frame": {"error": {"message": "setup failed"}}},
        {"type": "timeout", "reason": "caller_wait"},
        {"type": "bridge_failure", "error": "TimeoutError"},
    ]
    for failure in failures:
        run = deepcopy(successful)
        run.events.append(failure)
        assert run.error is None
        assert run.termination["type"] == "caller_hang_up"
        assert asyncio.run(capture.score_case(case, run, now)) == [f"call event: {failure['type']}"]
    for reason in ("reconnect_failed", "silence_timeout", "max_duration", "unknown_reason", None):
        run = deepcopy(successful)
        run.events[-1]["frame"]["reason"] = reason
        assert asyncio.run(capture.score_case(case, run, now)) == [f"call ended: {reason}"]


def test_capture_still_requires_callback_destination_time_and_readback(callback_capture, monkeypatch):
    case, successful, now = callback_capture
    for notices, problem in (
        ([], "no callback was scheduled"),
        (["Перезвон на +375009530087 10.09 в 14:39"], "phone: want"),
        (["Перезвон на +375009530098 10.09 в 15:39"], "time: want within"),
    ):
        run = deepcopy(successful)
        run.conv.notices = notices
        assert any(problem in message for message in asyncio.run(capture.score_case(case, run, now)))
    run = deepcopy(successful)
    dated = next(case for case in capture.CASES if case.name == "time-tomorrow-afternoon")
    run.conv.notices = ["Перезвон 11.09 в 15:00 — в тестовом звонке не создаётся."]
    assert asyncio.run(capture.score_case(dated, run, now)) == []
    run.conv.notices = ["Перезвон 11.09 в 16:00 — в тестовом звонке не создаётся."]
    assert any("time: want" in message for message in asyncio.run(capture.score_case(dated, run, now)))
    readback = next(case for case in capture.CASES if case.name == "order-id-digits")
    assert any("readback:" in message for message in asyncio.run(capture.score_case(readback, run, now)))
    run.conv.assistant_text = "Номер заказа: триста двадцать один сорок семь"
    assert asyncio.run(capture.score_case(readback, run, now)) == []
    judged = next(case for case in capture.CASES if case.name == "address-full")
    judge = AsyncMock(return_value=SimpleNamespace(passed=False, reason="wrong address"))
    monkeypatch.setattr(capture, "_judge_goal", judge)
    assert asyncio.run(capture.score_case(judged, run, now)) == ["judge: wrong address"]
    judge.assert_awaited_once_with(judged.judge_goal, run.conv.dialogue)


def test_missing_and_mixed_costs_print_unknown_without_erasing_real_zero(monkeypatch, capsys, callback_capture):
    now = datetime(2026, 9, 9, 12, 0, tzinfo=ZoneInfo("Europe/Minsk"))
    case, captured, _ = callback_capture
    for costs, expected in [
        ([0.0, 0.0], "$0.000"),
        ([0.1, 0.2], "$0.300"),
        ([None, 0.2], "unknown"),
        ([0.1, None], "unknown"),
    ]:
        runs = [
            shared.BridgeRun(
                conv=caller.ConvResult(
                    "assistant: Готово", "Готово", [], notices=["Перезвон на +375009530098 09.09 в 12:05"]
                ),
                caller_usd=cost,
                events=deepcopy(captured.events),
            )
            for cost in costs
        ]

        class Auth:
            def refresh_if_needed(self):
                pass

        class Clock:
            @staticmethod
            def now(_tz):
                return now

        async def setup(*_args):
            return "fixture"

        with monkeypatch.context() as patch:
            patch.setattr(capture, "check_server", lambda *_args: None)
            patch.setattr(capture, "get_auth_headers", lambda *_args: Auth())
            patch.setattr(capture, "_setup_assistant", setup)
            patch.setattr(capture.CONFIG, "GOOGLE_API_KEY", "fixture")
            patch.setattr(capture, "datetime", Clock)
            patch.setattr(capture, "run_bridge_for", AsyncMock(side_effect=runs))
            assert asyncio.run(capture.main_async([case.name], 2, "medium", False, "gemini", "test", False, None)) == 0
        assert f"caller-side total: {expected}" in capsys.readouterr().out


async def observed_openai_bridge(monkeypatch, assistant_messages, caller_messages, on_send):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}, *assistant_messages])
    actor = Socket(caller_messages)
    sent = []
    real_sleep = asyncio.sleep
    existing_tasks = asyncio.all_tasks()

    async def fast_sleep(seconds):
        await real_sleep(0.01 if seconds == 0.3 else 0)

    async def observe_send(message):
        sent.append(message)
        result = on_send(message, assistant, actor)
        if inspect.isawaitable(result):
            await result

    assistant.on_send = observe_send
    monkeypatch.setattr(
        shared.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/api/playground/" in url else actor,
    )
    monkeypatch.setattr(shared, "_wait_quiet", AsyncMock(return_value=True))
    monkeypatch.setattr(shared.asyncio, "sleep", fast_sleep)
    run = await asyncio.wait_for(
        shared._bridge(
            {"Authorization": "Bearer test"},
            "test",
            "unchanged goal",
            "medium",
            "free",
            [],
            False,
            None,
            [],
            shared.CallerModel.REALTIME,
        ),
        2,
    )
    assert asyncio.all_tasks() == existing_tasks
    return run, sent


def test_openai_bridge_retains_full_terminal_before_or_after_caller_hangup(monkeypatch, callback_capture):
    case, captured, now = callback_capture
    messages = [
        *captured.transcript_events,
        {"type": "test_mode", "message": captured.conv.notices[0]},
    ]
    hangup = {
        "type": "response.function_call_arguments.done",
        "name": "hang_up",
        "call_id": "call_5JdhZod8cn2h9vAS4kn6cRiE",
        "arguments": "{}",
    }
    usage = {"input_tokens": 0, "output_tokens": 0}
    for first in ("server", "caller"):
        for action in (None, "opt_out", "callback_cancelled"):
            terminal = {
                "type": "call_ended",
                "reason": "assistant_request" if first == "server" else "client_end",
                "compensations": {"fragment_continuation": 1, **({action: 1} if action else {})},
                "tools": {"read": 1},
                "turn_latency": {"turn_count": 3},
                "caller_turns": {"rescore": 2, "cap": 1},
                "caller_turn_rungs": {"rescore:r1": 2, "cap:rcap": 1},
            }

            def finish(first, terminal, message, assistant, actor):
                if message["type"] == "end":
                    if first == "caller":
                        assistant.incoming.put_nowait(terminal)
                    actor.incoming.put_nowait({"type": "response.done", "response": {"usage": usage}})

            with monkeypatch.context() as patch:
                run, sent = asyncio.run(
                    observed_openai_bridge(
                        patch,
                        messages + ([terminal] if first == "server" else []),
                        [hangup] if first == "caller" else [],
                        partial(finish, first, terminal),
                    )
                )
            assert run.error is None
            assert run.termination["type"] == ("server_end" if first == "server" else "caller_hang_up")
            ended = [event for event in run.events if event["type"] == "server_end"]
            assert len(ended) == 1
            assert ended[0]["frame"] == terminal
            assert ended[0]["reason"] == terminal["reason"]
            assert ended[0]["at"] >= run.termination["at"]
            if first == "caller":
                assert run.termination["call"] == hangup
                assert [event["type"] for event in run.events].index("client_end_sent") < run.events.index(ended[0])
            assert run.conv.notices == captured.conv.notices
            assert run.caller_usage == [usage]
            assert run.caller_usd == 0
            assert {"type": "end"} in sent
            assert asyncio.run(capture.score_case(case, run, now)) == (
                [f"unexpected action: {action}"] if action else []
            )


def test_openai_bridge_errors_reach_the_capture_scorer_even_after_hangup(monkeypatch, callback_capture):
    case, captured, now = callback_capture
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}
    for source in ("assistant", "caller"):
        for first in ("error", "hangup"):
            error = {"type": "error", **({"message": "assistant rejected"} if source == "assistant" else {})}
            usage = {"input_tokens": 0, "output_tokens": 0}

            def fail_after_end(first, source, error, usage, message, assistant, actor):
                if message["type"] == "end" and first == "hangup":
                    (assistant if source == "assistant" else actor).incoming.put_nowait(error)
                if message["type"] == "end" and source == "caller":
                    actor.incoming.put_nowait({"type": "response.done", "response": {"usage": usage}})

            with monkeypatch.context() as patch:
                run, _ = asyncio.run(
                    observed_openai_bridge(
                        patch,
                        [
                            *captured.transcript_events,
                            {"type": "test_mode", "message": captured.conv.notices[0]},
                            *([error] if first == "error" and source == "assistant" else []),
                        ],
                        [hangup] if first == "hangup" else ([error, hangup] if source == "caller" else []),
                        partial(fail_after_end, first, source, error, usage),
                    )
                )
            assert run.error
            assert run.termination["type"] == (
                "server_error" if first == "error" and source == "assistant" else "caller_hang_up"
            )
            errors = [event for event in run.events if event["type"] == "server_error"]
            assert len(errors) == 1
            assert errors[0]["frame"] == error
            assert errors[0]["source"] == source
            if source == "caller":
                assert run.caller_usage == [usage]
            assert asyncio.run(capture.score_case(case, run, now))[0].startswith("call error:")
            run.error = None
            assert asyncio.run(capture.score_case(case, run, now)) == [
                "call event: server_error",
                "missing server terminal evidence",
            ]


def test_openai_bridge_reports_receiver_failure_and_timeout(monkeypatch):
    for message, kind in ((RuntimeError("receiver failed"), "task_failure"), (None, "task_closed")):
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(observed_openai_bridge(patch, [], [message], lambda *_args: None))
        assert run.error
        assert run.termination["type"] == kind
        assert run.termination["task"] == "caller_receiver"
    with monkeypatch.context() as patch:
        patch.setattr(shared, "FREE_WALL_CLOCK_S", 0.01)
        run, _ = asyncio.run(observed_openai_bridge(patch, [], [], lambda *_args: None))
    assert run.error == "caller wait timed out"
    assert run.termination["type"] == "timeout"


def test_openai_bridge_retains_drain_failure_during_hangup_cleanup(monkeypatch):
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}

    async def fail_on_cancel(message, _assistant, actor):
        if message["type"] == "audio":
            actor.incoming.put_nowait(hangup)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("drain failed during cancellation") from None

    run, _ = asyncio.run(
        observed_openai_bridge(
            monkeypatch,
            [],
            [{"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x01\x02" * 1000).decode()}],
            fail_on_cancel,
        )
    )
    assert run.termination["type"] == "caller_hang_up"
    assert "drain failed during cancellation" in run.error
    assert any(event["type"] == "task_failure" and event["task"] == "caller_drain" for event in run.events)


def test_openai_bridge_outer_cancellation_does_not_leave_the_drain_running(monkeypatch):
    async def cancel():
        existing_tasks = asyncio.all_tasks()
        sending = asyncio.Event()

        async def hold_audio(message, _assistant, _actor):
            if message["type"] == "audio":
                sending.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(
            observed_openai_bridge(
                monkeypatch,
                [],
                [{"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x01\x02" * 1000).decode()}],
                hold_audio,
            )
        )
        try:
            await asyncio.wait_for(sending.wait(), 1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert asyncio.all_tasks() == existing_tasks

    asyncio.run(cancel())


def test_openai_bridge_cleanup_without_a_server_terminal_is_bounded(monkeypatch, callback_capture):
    case, captured, now = callback_capture
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}
    run, sent = asyncio.run(
        observed_openai_bridge(
            monkeypatch,
            [*captured.transcript_events, {"type": "test_mode", "message": captured.conv.notices[0]}],
            [hangup],
            lambda *_args: None,
        )
    )
    assert run.error is None
    assert run.termination["type"] == "caller_hang_up"
    assert not any(event["type"] == "server_end" for event in run.events)
    assert {"type": "end"} in sent
    assert run.conv.notices == captured.conv.notices
    assert asyncio.run(capture.score_case(case, run, now)) == ["missing server terminal evidence"]
    run.events = []
    run.termination = None
    assert asyncio.run(capture.score_case(case, run, now)) == ["missing server terminal evidence"]
    for frame in (
        None,
        {},
        {"type": "call_ended", "reason": "client_end"},
        {"type": "call_ended", "reason": "client_end", "compensations": None},
        {"type": "call_ended", "reason": "client_end", "compensations": []},
        {"reason": "client_end", "compensations": {}},
    ):
        run.events = [{"type": "server_end", "reason": "client_end", "frame": frame}]
        assert asyncio.run(capture.score_case(case, run, now)) == ["incomplete server terminal evidence"], frame
    run.events = deepcopy(captured.events)
    run.events[-1]["frame"]["compensations"] = {}
    assert asyncio.run(capture.score_case(case, run, now)) == []


def test_openai_bridge_prices_only_complete_consistent_observed_usage(monkeypatch):
    good = {
        "input_tokens": 1100,
        "output_tokens": 2000,
        "input_token_details": {"audio_tokens": 1000, "text_tokens": 100, "cached_tokens": 0},
        "output_token_details": {"audio_tokens": 2000, "text_tokens": 0},
    }
    cached = {
        **good,
        "input_token_details": {
            **good["input_token_details"],
            "cached_tokens": 500,
            "cached_tokens_details": {"audio_tokens": 400, "text_tokens": 100},
        },
    }
    variants = [
        ([], None),
        ([None], None),
        ([{}], None),
        ([{"input_tokens": 0, "output_tokens": 0}], 0.0),
        ([{"input_tokens": 0, "output_tokens": 0, "input_token_details": []}], None),
        ([good], 0.1604),
        ([cached], 0.1474),
        ([good, None], None),
        ([None, good], None),
        ([{"input_tokens": 100, "output_tokens": 100}], None),
        ([{**good, "input_tokens": 1101}], None),
        ([{**good, "output_token_details": {}}], None),
        ([{**good, "input_token_details": {"audio_tokens": 1000, "text_tokens": 100}}], None),
        ([{**good, "input_token_details": {**good["input_token_details"], "cached_tokens": 100}}], None),
        ([{**cached, "input_token_details": {**cached["input_token_details"], "cached_tokens": 499}}], None),
        (
            [
                {
                    **cached,
                    "input_token_details": {
                        **cached["input_token_details"],
                        "cached_tokens_details": {"audio_tokens": 0, "text_tokens": 500},
                    },
                }
            ],
            None,
        ),
    ]
    for usages, expected in variants:
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(
                observed_openai_bridge(
                    patch,
                    [],
                    [
                        *[{"type": "response.done", "response": {"usage": usage}} for usage in usages],
                        {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "actor-end"},
                    ],
                    lambda *_args: None,
                )
            )
        if expected is None:
            assert run.caller_usd is None, usages
        else:
            assert run.caller_usd == pytest.approx(expected), usages
    measured = shared.TokenUsage(input_audio=1000, input_text=100, output_audio=2000)
    assert shared._caller_usd(measured) == pytest.approx(0.1604)


def test_deadlines_are_reported_and_external_cancellation_still_propagates(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(caller, "GEMINI_WALL_CLOCK_S", 30.01)
        run, _ = asyncio.run(observed_bridge(patch, [], [], lambda *_args: None))
    assert run.termination["type"] == "timeout"
    assert run.termination["reason"] == "caller_wait"
    assert run.error

    async def blocked_setup(_socket):
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(Socket, "recv", blocked_setup)
        patch.setattr(caller, "GEMINI_WALL_CLOCK_S", 0.01)
        run, _ = asyncio.run(observed_bridge(patch, [], [], lambda *_args: None))
    assert run.termination["type"] == "timeout"
    assert run.termination["reason"] == "bridge_or_setup"
    assert run.error

    async def cancel_bridge(patch):
        task = asyncio.create_task(observed_bridge(patch, [], [], lambda *_args: None))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with monkeypatch.context() as patch:
        patch.setattr(Socket, "recv", blocked_setup)
        asyncio.run(cancel_bridge(patch))


@pytest.mark.parametrize("phase", ["before_audio", "quiet", "settling", "normal"])
def test_greeting_termination_cleans_up_waits_without_starting_caller_audio(monkeypatch, phase):
    async def measure(terminal):
        assistant = Socket([])
        pcm = b"\x01\x02" * (caller.FRAME_BYTES // 2)
        gemini = Socket([audio_message(pcm, True)])
        quiet_started = asyncio.Event()
        quiet_release = asyncio.Event()
        settling = asyncio.Event()
        quiet_cleaned = False
        sent = []
        real_sleep = asyncio.sleep
        existing_tasks = asyncio.all_tasks()

        async def quiet(*_args):
            nonlocal quiet_cleaned
            quiet_started.set()
            try:
                await quiet_release.wait()
            finally:
                await real_sleep(0)
                quiet_cleaned = True

        async def fast_sleep(seconds):
            if seconds == 1.0:
                settling.set()
                if phase == "settling":
                    await asyncio.Event().wait()
            await real_sleep(0)

        def receive(message):
            sent.append(message)
            if message["type"] == "audio":
                assistant.incoming.put_nowait({"type": "call_ended", "reason": "after_caller_audio"})

        assistant.on_send = receive
        with monkeypatch.context() as patch:
            patch.setattr(
                caller.websockets,
                "connect",
                lambda url, **_kwargs: gemini if "googleapis" in url else assistant,
            )
            patch.setattr(caller, "_wait_quiet", quiet)
            patch.setattr(caller.asyncio, "sleep", fast_sleep)
            bridge = asyncio.create_task(
                caller._bridge(
                    {"Authorization": "Bearer test"},
                    "test",
                    "unchanged goal",
                    "test",
                    False,
                    None,
                )
            )
            try:
                await asyncio.wait_for(gemini.incoming.join(), 1)
                assert sent == []
                if phase != "before_audio":
                    assistant.incoming.put_nowait({"type": "audio", "audio": base64.b64encode(b"greeting").decode()})
                    await asyncio.wait_for(quiet_started.wait(), 1)
                    assert sent == []
                if phase in {"settling", "normal"}:
                    quiet_release.set()
                    await asyncio.wait_for(settling.wait(), 1)
                if phase != "normal":
                    socket, message, kind, error = terminal
                    (assistant if socket == "assistant" else gemini).incoming.put_nowait(message)
                run = await asyncio.wait_for(bridge, 1)
                assert asyncio.all_tasks() == existing_tasks
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

        assert quiet_cleaned == (phase != "before_audio")
        assert settling.is_set() == (phase in {"settling", "normal"})
        if phase == "normal":
            assert run.error is None
            assert run.termination["reason"] == "after_caller_audio"
            assert base64.b64decode(sent[0]["audio"]) == pcm
        else:
            assert run.termination["type"] == kind
            assert (run.error is None) == (error is None)
            if error:
                assert error in run.error
            assert run.termination["queued_audio_chunks"] == 1
            assert sent == [{"type": "end"}]

    terminals = [
        ("assistant", {"type": "error", "message": "early reject"}, "server_error", "early reject"),
        ("assistant", {"type": "call_ended", "reason": "assistant_request"}, "server_end", None),
        ("caller", {"toolCall": {"functionCalls": [{"id": "early-end", "name": "hang_up"}]}}, "caller_hang_up", None),
        ("caller", RuntimeError("receiver failed"), "task_failure", "receiver failed"),
        ("caller", None, "task_closed", "caller_receiver"),
    ]
    for terminal in terminals if phase == "before_audio" else terminals[:1]:
        asyncio.run(measure(terminal))
