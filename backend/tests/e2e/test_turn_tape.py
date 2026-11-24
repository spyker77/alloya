import asyncio
import random
from contextlib import asynccontextmanager, nullcontext
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin
from src.models import Message
from tests.e2e import speaking_participant as participant
from tests.e2e import test_carrier_leg as carrier
from tests.e2e import turn_tape
from tests.e2e.audio import (
    FRAME_MS,
    INJECTED_VOICE_HZ,
    REPLY_VOICE_HZ,
    SAMPLE_RATE,
    attenuate,
    mix,
    rms,
    speech_like_pcm,
)
from tests.e2e.conftest import _assistant_transcripts
from tests.e2e.fake_yandex import FOLLOWUP_ANSWER_CHUNKS
from tests.e2e.turn_tape import (
    AUDIBLE_RMS,
    MARKER_RMS_FLOOR,
    audio_runs,
    first_audible_at,
    longest_run_from,
    tone_levels,
)


def _frames(start: float, seconds: float, level: float, step: float = 0.02) -> list[tuple[float, float]]:
    return [(start + i * step, level) for i in range(int(seconds / step))]


def _audio_frames(start: float, seconds: float, tone: int) -> list[tuple[float, bytes]]:
    pcm = ulaw2lin(lin2ulaw(speech_like_pcm(round(seconds * 1000), SAMPLE_RATE, tone)))
    size = SAMPLE_RATE * FRAME_MS // 1000 * 2
    return [
        (start + index * FRAME_MS / 1000, pcm[offset : offset + size])
        for index, offset in enumerate(range(0, len(pcm), size))
    ]


def test_recording_tone_measurement_tolerates_small_drift_without_accepting_missing_or_brief_audio():
    silence = b"\x00" * SAMPLE_RATE * 2
    for hz in (1778, 1777, 1776, 1775, 1779):
        pcm = participant.tone_pcm(2.0, hz)
        assert participant.tone_energy_ratio(pcm, 1777) > 0.10, hz

    for pcm in (
        b"",
        silence * 2,
        participant.tone_pcm(2.0, 120),
        participant.tone_pcm(2.0, 1800),
        random.Random(0).randbytes(SAMPLE_RATE * 4),
        participant.tone_pcm(0.9, 1778),
    ):
        assert participant.tone_energy_ratio(pcm, 1777) < 0.10

    for hz in (1777, 1778):
        for seconds in (0.01, 0.02, 0.05, 0.09):
            burst = participant.tone_pcm(seconds, hz)
            for offset in (0.0, 0.49, 0.98):
                prefix = silence[: round(offset * SAMPLE_RATE) * 2]
                pcm = (prefix + burst).ljust(len(silence) * 2, b"\x00")
                assert participant.tone_energy_ratio(pcm, 1777) < 0.10, (hz, seconds, offset)


async def test_caller_pacing_preserves_quiet_audio_and_echo_without_catching_up_after_stalls(monkeypatch):
    step = FRAME_MS / 1000
    samples = SAMPLE_RATE * FRAME_MS // 1000
    quiet = [value.to_bytes(2, "little", signed=True) * samples for value in (16, 32, 48, 64, 80, 96)]
    echo = [value.to_bytes(2, "little", signed=True) * samples for value in (8, 24)]

    async def exercise(stall, queued_before_stall):
        clock = SimpleNamespace(now=100.0)
        captured = []
        echo_at = []
        final_pending = []

        async def capture(frame):
            captured.append((clock.now, bytes(frame.data)))
            if len(captured) == (6 if queued_before_stall else 9):
                waiter = asyncio.create_task(line.drained())
                await asyncio.sleep(0)
                final_pending.append(not waiter.done())
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            clock.now += step
            if len(captured) == 3 and stall:
                clock.now += 0.4
            if len(captured) in (1, 2) and queued_before_stall:
                if len(captured) == 1:
                    for _ in range(3):
                        line.hear(participant.SILENT_FRAME)
                line.hear(echo[len(captured) - 1])
                echo_at.append(clock.now + 0.04)
            if len(captured) == 3 and not queued_before_stall:
                line.enqueue(b"".join(quiet))
            if len(captured) in (3, 4) and not queued_before_stall:
                line.hear(echo[len(captured) - 3])
                echo_at.append(clock.now + 0.04)
            if len(captured) == 12:
                raise asyncio.CancelledError()

        async def extra_schedule(seconds):
            clock.now += seconds + 0.0008

        line = participant.CallerLine(SimpleNamespace(capture_frame=capture), 0.5, 40)
        if queued_before_stall:
            line.enqueue(b"".join(quiet))
        with monkeypatch.context() as patch:
            patch.setattr(participant, "time", SimpleNamespace(monotonic=lambda: clock.now))
            patch.setattr(participant, "asyncio", SimpleNamespace(sleep=extra_schedule))
            with pytest.raises(asyncio.CancelledError):
                await line.pace()

        intervals = [right[0] - left[0] for left, right in pairwise(captured)]
        expected_intervals = [step] * len(intervals)
        if stall:
            expected_intervals[2] += 0.4
        assert intervals == pytest.approx(expected_intervals)
        assert final_pending == [True]
        expected = ([] if queued_before_stall else [participant.SILENT_FRAME] * 3) + quiet
        expected.extend([participant.SILENT_FRAME] * (len(captured) - len(expected)))
        echo_index = -1
        for due, frame in zip(echo_at, echo, strict=True):
            echo_index = next(i for i, (at, _) in enumerate(captured) if i > echo_index and at >= due)
            expected[echo_index] = mix(expected[echo_index], attenuate(frame, 0.5))
        assert [pcm for _, pcm in captured] == expected
        assert line.echoed_frames == 2 and line.pending_frames() == 0
        await line.drained()

    for stall in (False, True):
        for queued_before_stall in (False, True):
            await exercise(stall, queued_before_stall)

    clock = SimpleNamespace(now=1.0)
    captured = []

    async def capture(frame):
        captured.append(bytes(frame.data))
        clock.now += step
        if len(captured) == 5:
            raise asyncio.CancelledError()

    line = participant.CallerLine(SimpleNamespace(capture_frame=capture), 1.0, 40)
    phrase = [echo[0], *[participant.SILENT_FRAME] * 3, echo[1]]
    with monkeypatch.context() as patch:
        patch.setattr(participant, "time", SimpleNamespace(monotonic=lambda: clock.now))
        for frame in [participant.SILENT_FRAME, *phrase]:
            line.hear(frame)
            clock.now += step
        clock.now += 0.4
        with pytest.raises(asyncio.CancelledError):
            await line.pace()
    assert captured == phrase

    class SourceReady(Exception):
        pass

    def native_source(sample_rate, channels, queue_size_ms=1000):
        assert sample_rate == SAMPLE_RATE and channels == 1
        assert queue_size_ms <= FRAME_MS
        raise SourceReady()

    monkeypatch.setattr(participant.rtc, "AudioSource", native_source)
    with pytest.raises(SourceReady):
        async with participant.speaking_participant("ws://127.0.0.1", "test", "test" * 8, "room", "caller"):
            pytest.fail("Source configuration was not exercised")


@pytest.mark.parametrize("codec", [False, True], ids=["uniform", "codec-envelope"])
def test_a_clip_that_plays_to_the_end_is_one_long_run(codec):
    voice = (
        tone_levels(_audio_frames(3.0, 12.0, INJECTED_VOICE_HZ), INJECTED_VOICE_HZ)
        if codec
        else _frames(3.0, 12.0, 3000.0)
    )
    heard = _frames(0.0, 3.0, 0.0) + voice + _frames(15.0, 2.0, 0.0)

    runs = audio_runs(heard, floor=MARKER_RMS_FLOOR)
    assert len(runs) == 1 and runs[0] == pytest.approx((3.0, 14.98), abs=0.04)
    assert runs[0][1] - runs[0][0] > 11.9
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


def test_carrier_tones_separate_adjacent_clips_after_codec_without_a_silence_gap():
    heard = _audio_frames(0.0, 3.0, INJECTED_VOICE_HZ) + _audio_frames(3.0, 1.5, REPLY_VOICE_HZ)
    assert len(audio_runs([(at, rms(pcm)) for at, pcm in heard])) == 1
    for tone, expected in ((INJECTED_VOICE_HZ, (0.0, 2.98)), (REPLY_VOICE_HZ, (3.0, 4.48))):
        runs = audio_runs(tone_levels(heard, tone), floor=MARKER_RMS_FLOOR)
        assert len(runs) == 1
        assert runs[0] == pytest.approx(expected, abs=0.04)
    assert tone_levels([(0.0, b""), (1.0, b"\x00" * 320)], REPLY_VOICE_HZ) == [(0.0, 0.0), (1.0, 0.0)]


@pytest.mark.parametrize("cumulative", [False, True], ids=["per-item", "cumulative"])
@pytest.mark.parametrize(
    "fault",
    [
        None,
        "adjacent_answer",
        "shifted_reply",
        "wrong_input",
        "before_caller",
        "late_cut",
        "no_answer_audio",
        "notice_only",
        "talks_over",
        "lost_continuation",
    ],
)
async def test_carrier_talkover_checks_confirmation_and_the_complete_heard_journey(monkeypatch, fault, cumulative):
    now = 100.0
    sends = 0
    followup = "".join(FOLLOWUP_ANSWER_CHUNKS[1 if fault == "shifted_reply" else 0])

    async def advance(seconds):
        nonlocal now
        now += seconds

    async def pcm(*args, **kwargs):
        nonlocal now, sends
        sends += 1
        now += 1.1 if fault == "adjacent_answer" and sends == 2 else 4.0

    clip_seconds = 1.5 if fault == "before_caller" else 4.0 if fault == "late_cut" else 2.7
    heard_pcm = _audio_frames(110.0, clip_seconds, INJECTED_VOICE_HZ)
    if fault != "no_answer_audio":
        answer_at = 113.0 if fault == "talks_over" else 112.7 if fault == "adjacent_answer" else 116.0
        heard_pcm += _audio_frames(
            answer_at,
            12.0 if fault == "notice_only" else 1.5,
            INJECTED_VOICE_HZ if fault == "notice_only" else REPLY_VOICE_HZ,
        )
    line = SimpleNamespace(
        heard=[(at, rms(pcm)) for at, pcm in heard_pcm],
        heard_pcm=heard_pcm,
        describe=lambda: "confirmed early segment, then continuation",
    )

    @asynccontextmanager
    async def speaking(*args, **kwargs):
        yield SimpleNamespace(pcm=pcm, line=line)

    async def settled(*args):
        nonlocal now
        now = 110.0
        return now

    transcripts = [
        {"at": 108.0, "text": carrier.ORDER_TURNS[0], "caller": True},
        {"at": 112.8, "text": carrier.ORDER_TURNS[1], "caller": True},
        {"at": 115.8, "text": carrier.ORDER_TURNS[2], "caller": True},
    ]
    for index, event in enumerate(transcripts):
        event["item_id"] = f"item_heard_{index}"
    replies = [
        {
            "response_id": "resp_followup",
            "input_item_id": transcripts[0 if fault == "wrong_input" else -1]["item_id"],
            "text": followup,
            "completed": True,
        }
    ]
    if fault == "adjacent_answer":
        transcripts[1]["at"] = 112.685
        transcripts[2]["at"] = 112.69
    if cumulative:
        for index, event in enumerate(transcripts):
            event["text"] = " ".join(carrier.ORDER_TURNS[: index + 1])
    messages = [*carrier.ORDER_TURNS[:3], followup]
    if fault == "lost_continuation":
        messages.remove(carrier.ORDER_TURNS[2])
    monkeypatch.setattr(carrier, "speaking_participant", speaking)
    monkeypatch.setattr(carrier, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(carrier, "asyncio", SimpleNamespace(sleep=advance))
    monkeypatch.setattr(carrier, "caller_phrase", lambda: b"\x00" * (carrier.SAMPLE_RATE * 7))
    monkeypatch.setattr(carrier, "line_settled", settled)
    monkeypatch.setattr(carrier, "check_in_started", AsyncMock(return_value=110.0))
    with nullcontext() if fault in (None, "adjacent_answer", "shifted_reply") else pytest.raises(AssertionError):
        await carrier.test_a_caller_who_talks_over_the_check_in_on_the_carrier_is_still_answered(
            "workspace",
            AsyncMock(return_value="room"),
            AsyncMock(side_effect=[[carrier.ANSWER], *[[carrier.ANSWER, followup]] * 20]),
            AsyncMock(return_value=messages),
            AsyncMock(return_value=SimpleNamespace(cost_details={"caller_turns": {"model": 3}})),
            AsyncMock(),
            AsyncMock(),
            AsyncMock(return_value={"transcripts": transcripts, "replies": replies}),
        )
    assert sends == 2


@pytest.mark.parametrize("answer_delay", [None, 0.3, 1.6])
async def test_carrier_warmup_waits_for_its_answer_audio_before_waiting_for_the_check_in(monkeypatch, answer_delay):
    now = 100.0
    heard = _frames(90.0, 1.0, 1000.0)
    line = SimpleNamespace(heard=heard, describe=lambda: "controlled carrier audio")

    async def advance(seconds):
        nonlocal now
        now += seconds
        if answer_delay is not None and now >= 100.0 + answer_delay and first_audible_at(heard, 100.0) is None:
            heard.extend(_frames(100.0 + answer_delay, 1.0, 1000.0))

    monkeypatch.setattr(turn_tape, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(turn_tape, "asyncio", SimpleNamespace(sleep=advance))
    with nullcontext() if answer_delay is not None else pytest.raises(AssertionError, match="answer audio"):
        settled_at = await carrier.line_settled(line, 100.0)
        assert settled_at >= 100.0 + answer_delay + 1.0 + 1.4


def test_the_synthetic_voice_is_audible_and_silence_is_not():
    for tone in (INJECTED_VOICE_HZ, REPLY_VOICE_HZ):
        assert rms(speech_like_pcm(200, SAMPLE_RATE, tone)) > AUDIBLE_RMS
    assert rms(b"\x00" * 320) == 0.0


def test_echo_arithmetic_keeps_the_signal_inside_int16():
    loud = speech_like_pcm(40, SAMPLE_RATE, REPLY_VOICE_HZ)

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


def controlled_carrier(monkeypatch, heard: list[tuple[float, float]]) -> tuple:
    clock = SimpleNamespace(now=100.0)

    async def send_pcm(*args, **kwargs):
        clock.now = 110.0

    line = SimpleNamespace(
        heard=heard,
        heard_pcm=[
            (at, speech_like_pcm(FRAME_MS, SAMPLE_RATE, REPLY_VOICE_HZ)) for at, level in heard if level >= AUDIBLE_RMS
        ],
        echoed_frames=1,
        describe=lambda: "controlled carrier audio",
    )

    @asynccontextmanager
    async def speaking(*args, **kwargs):
        yield SimpleNamespace(pcm=send_pcm, line=line)

    monkeypatch.setattr(carrier, "speaking_participant", speaking)
    monkeypatch.setattr(carrier, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(carrier, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(carrier, "decode_to_pcm", lambda _: b"")
    monkeypatch.setattr(carrier, "caller_monologue", lambda: b"")
    call = SimpleNamespace(
        cost_details={
            "caller_audio": {"transcripts": 1},
            "caller_turns": {"cap": 1},
            "caller_turn_rungs": {"cap": 1},
            "caller_resumed_after_commit": {},
            "caller_eou_scores": {},
        }
    )
    return (
        "isolated-control",
        AsyncMock(return_value="room"),
        AsyncMock(side_effect=[["greeting"], ["greeting", "answer"]]),
        AsyncMock(return_value=call),
        AsyncMock(),
        AsyncMock(),
    )


@pytest.mark.parametrize("audible", [True, False])
@pytest.mark.parametrize("fixture_id", ["monologue", *carrier.DIRECTED_CLIPS])
async def test_monologue_scenarios_require_delivered_answer_audio(monkeypatch, fixture_id, audible):
    args = controlled_carrier(monkeypatch, _frames(111.0, 1.0, 1000.0) if audible else [])
    with nullcontext() if audible else pytest.raises(AssertionError, match="without answer audio"):
        if fixture_id == "monologue":
            await carrier.test_a_hesitant_monologue_on_an_echoing_line_is_one_turn_answered_once_and_never_talked_over(
                *args
            )
        else:
            await carrier.test_a_directed_caller_clip_is_not_cut_into_half_replies(fixture_id, *args)
    assert all(call.args == ("isolated-control", "room") for call in args[2].await_args_list)


async def test_a_reply_played_over_the_caller_that_left_no_answer_is_the_premature_reply_defect(monkeypatch):
    args = controlled_carrier(monkeypatch, _frames(103.0, 1.5, 1000.0))

    with pytest.raises(carrier.PrematureReplyError):
        await carrier.test_a_directed_caller_clip_is_not_cut_into_half_replies("hesitant-open-verb", *args)


@pytest.mark.parametrize("fixture_id", ["monologue", *carrier.DIRECTED_CLIPS])
@pytest.mark.parametrize("fault", ["no_caller", "empty_answer", "idle_audio"])
async def test_monologue_scenarios_reject_vacuous_success(monkeypatch, fixture_id, fault):
    args = controlled_carrier(monkeypatch, _frames(111.0, 1.0, 1000.0))
    if fault == "no_caller":
        args[3].return_value.cost_details["caller_audio"]["transcripts"] = 0
    elif fault == "empty_answer":
        args[2].side_effect = [["greeting"], ["greeting", ""]]
    else:
        monkeypatch.setattr(carrier, "tone_levels", lambda *args: [])
    with pytest.raises(AssertionError):
        if fixture_id == "monologue":
            await carrier.test_a_hesitant_monologue_on_an_echoing_line_is_one_turn_answered_once_and_never_talked_over(
                *args
            )
        else:
            await carrier.test_a_directed_caller_clip_is_not_cut_into_half_replies(fixture_id, *args)
