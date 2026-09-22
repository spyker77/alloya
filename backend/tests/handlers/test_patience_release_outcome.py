import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.turn_engine import CommitText, ForwardAudio

FRAGMENT = "мне нужно записаться на"
SECOND_FRAGMENT = "а ещё я хотела спросить про"
REPLY = "Конечно, на какой день вас записать?"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


@pytest.fixture
async def quiet():
    handlers = []

    def configure(handler):
        handler.update_call_messages = AsyncMock(return_value=True)
        handler._launch_control_decision = Mock()
        handler._cp_commit_assistant_turn = AsyncMock()
        handler._cp_persist_audio_history = AsyncMock()
        handler._cp_send_response_audio = AsyncMock(wraps=handler._cp_send_response_audio)
        handler._cp_record_response_usage = AsyncMock()
        handler._cp_spawn_control_tail = Mock()
        handlers.append(handler)
        return handler

    yield configure
    tasks = [handler._patience_task for handler in handlers if handler._patience_task is not None]
    for task in tasks:
        if not task.done():
            task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for handler in handlers:
        await handler._cp_drain_history()
    errors = [result for result in results if isinstance(result, Exception)]
    if errors:
        raise ExceptionGroup("Patience release tasks failed", errors)


def response_done(text: str) -> dict:
    return {
        "response": {
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_audio", "transcript": text}],
                }
            ]
        }
    }


@LEGS
async def test_a_reply_finishing_inside_the_hold_is_still_the_callers_turn(factory, monkeypatch, quiet):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory(clock=DrivenClock()))

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    handler.turn.patience_deadline = handler.turn._now() + 0.01
    await handler._cp_finish_response(response_done(REPLY))

    handler._cp_commit_assistant_turn.assert_not_awaited()
    handler._cp_send_response_audio.assert_not_awaited()
    assert not any(message.speaker == SpeakerEnum.ASSISTANT for message in handler.state.messages)

    produced = handler._cp_spawn_control_tail.call_args.args[1]
    assert produced is True

    handler.clock.advance(0.02)
    await handler._patience_task
    await handler._cp_drain_history()
    handler._cp_send_response_audio.assert_awaited_once_with("AAAA")
    assert [message.content for message in handler.state.messages if message.speaker == SpeakerEnum.ASSISTANT] == [
        REPLY
    ]


@LEGS
async def test_a_reply_finished_before_the_caller_resumes_is_never_committed(factory, monkeypatch, quiet):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory(clock=DrivenClock()))

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    handler.turn.patience_deadline = handler.turn._now() + 10.0
    await handler._cp_finish_response(response_done(REPLY))
    handler.turn.on_speech_started()

    await handler._patience_task
    handler._cp_commit_assistant_turn.assert_not_awaited()
    handler._cp_send_response_audio.assert_not_awaited()
    assert not any(message.speaker == SpeakerEnum.ASSISTANT for message in handler.state.messages)


@LEGS
async def test_discarded_text_does_not_leak_into_a_later_released_turn(factory, monkeypatch, quiet):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory(clock=DrivenClock()))

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    handler.turn.gate_audio("item-1", "AAAA")
    await handler._cp_finish_response(response_done(REPLY))
    handler.turn.on_speech_started()

    await handler._cp_ingest_caller_transcript({"transcript": SECOND_FRAGMENT})
    handler.turn.gate_audio("item-2", "BBBB")
    handler.turn.patience_deadline = handler.turn._now() + 0.01
    handler._launch_patience_release()

    handler.clock.advance(0.02)
    await handler._patience_task
    handler._cp_commit_assistant_turn.assert_not_awaited()
    await handler._cp_drain_history()
    handler._cp_send_response_audio.assert_awaited_once_with("BBBB")
    assert [
        (message.content, message.interrupted)
        for message in handler.state.messages
        if message.speaker == SpeakerEnum.ASSISTANT
    ] == [("", False)]


@LEGS
async def test_a_reply_the_caller_talked_over_is_never_committed(factory, monkeypatch, quiet):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory(clock=DrivenClock()))

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    handler.turn.gate_audio("item-1", "AAAA")
    handler.turn.on_speech_started()
    await handler._cp_finish_response(response_done(REPLY))

    handler._cp_commit_assistant_turn.assert_not_awaited()
    await handler._patience_task
    handler._cp_send_response_audio.assert_not_awaited()
    assert not any(message.speaker == SpeakerEnum.ASSISTANT for message in handler.state.messages)


@LEGS
async def test_released_audio_holds_the_silence_clock_through_playback(factory, quiet):
    handler = quiet(factory(clock=DrivenClock()))
    handler._cp_hold_through_playback = Mock()
    handler._emit_audio_frame = AsyncMock(return_value=True)
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.state.turn_latency.mark_speech_stopped(handler.clock.now())
    handler.clock.advance(0.25)
    audio = "AAAAAAAA"

    completed, _ = await handler._deliver_released_audio([ForwardAudio(audio), CommitText(REPLY, None)])
    await handler._cp_drain_history()

    assert completed
    handler._cp_hold_through_playback.assert_called()
    assert handler.state.turn_latency.turns[-1].answer_source is HeardSourceEnum.PROVIDER
    assert handler.state.turn_latency.turns[-1].inference_ms == 250
    assert handler._cp_spoken_this_turn() == REPLY
    assert handler._cp_answer_origin.playback.pcm == handler._cp_response_pcm(audio)


@LEGS
async def test_a_caller_who_repeats_themselves_after_our_reply_is_answered_again(factory, quiet):
    handler = quiet(factory())
    handler._cp_commit_caller_turn = AsyncMock()

    await handler._cp_ingest_caller_transcript({"transcript": "алло"})
    turns_after_first = handler._cp_caller_turns
    handler._cp_mark_turn_answered(handler._cp_caller_turns)

    await handler._cp_ingest_caller_transcript({"transcript": "алло алло"})

    assert turns_after_first == 1
    assert handler._cp_caller_turns == 2
    assert [call.args[0] for call in handler._cp_commit_caller_turn.await_args_list] == ["алло", "алло"]


@LEGS
async def test_the_words_of_an_answered_turn_never_reappear_inside_the_next_one(factory, quiet):
    handler = quiet(factory())
    handler._cp_commit_caller_turn = AsyncMock()

    await handler._cp_ingest_caller_transcript({"transcript": "у меня сеть автомастерских"})
    handler._cp_mark_turn_answered(handler._cp_caller_turns)

    await handler._cp_ingest_caller_transcript({"transcript": "у меня сеть автомастерских да давай расскажи"})

    assert [call.args[0] for call in handler._cp_commit_caller_turn.await_args_list] == [
        "у меня сеть автомастерских",
        "да давай расскажи",
    ]
