from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tests.e2e import test_inbound_monologue as monologue
from tests.e2e.audio import attenuate, mix, rms, speech_like_pcm
from tests.e2e.conftest import _assistant_transcripts
from tests.e2e.turn_tape import AUDIBLE_RMS, audio_runs, first_audible_at, longest_run_from

from src.enums.telephony import SpeakerEnum
from src.models import Message


def _frames(start: float, seconds: float, level: float, step: float = 0.02) -> list[tuple[float, float]]:
    return [(start + i * step, level) for i in range(int(seconds / step))]


def test_a_clip_that_plays_to_the_end_is_one_long_run():
    heard = _frames(0.0, 3.0, 0.0) + _frames(3.0, 12.0, 3000.0) + _frames(15.0, 2.0, 0.0)

    assert [(round(s, 2), round(e, 2)) for s, e in audio_runs(heard)] == [(3.0, 14.98)]
    assert longest_run_from(heard, since=2.0) > 11.9
    assert first_audible_at(heard, since=0.0) == 3.0


def test_a_clip_cut_at_700_ms_is_a_short_run_followed_by_silence():
    heard = _frames(3.0, 0.7, 3000.0) + _frames(3.7, 11.3, 0.0)

    assert longest_run_from(heard, since=2.0) < 0.8


def test_a_brief_dropout_inside_a_clip_does_not_split_the_run():
    heard = _frames(3.0, 5.0, 3000.0) + _frames(8.0, 0.2, 0.0) + _frames(8.2, 5.0, 3000.0)

    assert len(audio_runs(heard)) == 1
    assert longest_run_from(heard, since=0.0) > 10.0


def test_runs_before_the_window_are_ignored():
    heard = _frames(0.0, 4.0, 3000.0) + _frames(4.0, 6.0, 0.0) + _frames(10.0, 1.0, 3000.0)

    assert round(longest_run_from(heard, since=9.0), 1) == 1.0


def test_the_synthetic_voice_is_audible_and_silence_is_not():
    assert rms(speech_like_pcm(200)) > AUDIBLE_RMS
    assert rms(b"\x00" * 320) == 0.0


def test_echo_arithmetic_keeps_the_signal_inside_int16():
    loud = speech_like_pcm(40)

    assert rms(attenuate(loud, 0.5)) < rms(loud)
    assert len(mix(loud, attenuate(loud, 0.5))) == len(loud)
    assert rms(mix(loud, loud)) >= rms(loud)


async def test_call_transcripts_do_not_include_other_calls_in_the_workspace(db_session, create_call):
    current = await create_call(call_sid="current-room")
    previous = await create_call(call_sid="previous-room")
    for call, text, sequence in (
        (current, "Здравствуйте!", 0),
        (previous, "Здравствуйте!", 0),
        (previous, "Ответ на прошлый вопрос", 1),
    ):
        db_session.add(Message(call_id=call.id, speaker=SpeakerEnum.ASSISTANT, content=text, sequence=sequence))
    await db_session.commit()
    assert await _assistant_transcripts(db_session, current.workspace_id, current.call_sid) == ["Здравствуйте!"]
    assert len(await _assistant_transcripts(db_session, current.workspace_id, None)) == 3


@pytest.mark.parametrize("audible", [True, False])
@pytest.mark.parametrize("fixture_id", ["monologue", *monologue.DIRECTED_CLIPS])
async def test_monologue_scenarios_require_delivered_answer_audio(monkeypatch, fixture_id, audible):
    now = 100.0

    async def send_pcm(*args, **kwargs):
        nonlocal now
        now = 110.0

    line = SimpleNamespace(
        heard=_frames(111.0, 1.0, 1000.0) if audible else [],
        echoed_frames=1,
        describe=lambda: "controlled carrier audio",
    )

    @asynccontextmanager
    async def speaking(*args, **kwargs):
        yield SimpleNamespace(pcm=send_pcm, line=line)

    monkeypatch.setattr(monologue, "speaking_participant", speaking)
    monkeypatch.setattr(monologue, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(monologue, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(monologue, "decode_to_pcm", lambda _: b"")
    monkeypatch.setattr(monologue, "caller_monologue", lambda: b"")
    call = SimpleNamespace(
        cost_details={
            "caller_audio": {"transcripts": 1},
            "caller_turns": {"cap": 1},
            "caller_turn_rungs": {"cap": 1},
            "caller_resumed_after_commit": {},
            "caller_eou_scores": {},
        }
    )
    args = (
        "isolated-control",
        AsyncMock(return_value="room"),
        AsyncMock(side_effect=[["greeting"], ["greeting", "answer"]]),
        AsyncMock(return_value=call),
        AsyncMock(),
        AsyncMock(),
    )
    with nullcontext() if audible else pytest.raises(AssertionError, match="without answer audio"):
        if fixture_id == "monologue":
            await (
                monologue.test_a_hesitant_monologue_on_an_echoing_line_is_one_turn_answered_once_and_never_talked_over(
                    *args
                )
            )
        else:
            await monologue.test_a_directed_caller_clip_is_not_cut_into_half_replies(fixture_id, *args)
    assert all(call.args == ("isolated-control", "room") for call in args[2].await_args_list)
