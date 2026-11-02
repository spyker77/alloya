import asyncio
import logging
import time
from pathlib import Path

import pytest

from src.config import CONFIG
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from src.handlers.call_helpers.messages import is_meaningful_transcript
from tests.e2e.actors.corpus import ACTORS_BY_ID
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ
from tests.e2e.caller import CALLER_RECORDING
from tests.e2e.fake_yandex import ANSWER, ORDER_TURNS
from tests.e2e.speaking_participant import (
    CARRIER_ECHO_DELAY_MS,
    CARRIER_ECHO_GAIN,
    SAMPLE_RATE,
    decode_to_pcm,
    speaking_participant,
)
from tests.e2e.turn_tape import (
    MARKER_RMS_FLOOR,
    audio_runs,
    first_audible_at,
    line_settled,
    longest_run_from,
    tone_levels,
)

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

CHECK_IN_AT_S = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
CLIP_SECONDS = 300 * 640 / 2 / SAMPLE_RATE
CLIP_SURVIVAL_SHARE = 0.8
TALK_OVER_AT_S = 2.0
CONFIRM_LAG_S = 3.0
PLAYOUT_SAMPLE_TOLERANCE_S = 0.1
ECHO_TRAILING_SILENCE_S = 0.5
ECHO_ANSWER_TIMEOUT_S = 20
ECHO_REPLY_MS = 1500


def caller_phrase() -> bytes:
    return decode_to_pcm(CALLER_RECORDING.read_bytes())


async def answered(call_assistant_transcripts, workspace_id, call_sid, text: str) -> list[str]:
    seen: list[str] = []
    for _ in range(ECHO_ANSWER_TIMEOUT_S):
        seen = await call_assistant_transcripts(workspace_id, call_sid)
        if any(text in transcript for transcript in seen):
            return seen
        await asyncio.sleep(1)
    return seen


async def check_in_started(line, since: float) -> float:
    deadline = time.monotonic() + CHECK_IN_AT_S + 25
    while time.monotonic() < deadline:
        started = first_audible_at(line.heard, since)
        if started is not None:
            return started
        await asyncio.sleep(0.2)
    raise AssertionError(f"the idle check-in never played: {line.describe()}")


@pytest.mark.echo
async def test_our_check_in_plays_through_its_own_echo_on_the_carrier(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    finalized_call,
    provider_shape,
    speechkit_shape,
):
    await provider_shape(script="echo", audible=True, audio_ms=ECHO_REPLY_MS)
    await speechkit_shape(chunks=300, audio="speech")
    caller_room = "e2e-echo"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "echo-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        answer_since = time.monotonic()
        await say.pcm(caller_phrase(), trailing_silence_s=ECHO_TRAILING_SILENCE_S)
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, ANSWER)
        assert any(ANSWER in transcript for transcript in seen)
        turns_before = len(seen)
        quiet_from = await line_settled(say.line, answer_since)

        started = await check_in_started(say.line, quiet_from)
        await asyncio.sleep(CLIP_SECONDS + 2)
        played = longest_run_from(say.line.heard, started)
        echoed = say.line.echoed_frames
        after = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"echo tape: check-in played {played:.1f}s of {CLIP_SECONDS:.0f}s, {say.line.describe()}")

    assert echoed > CLIP_SECONDS * 1000 / 20 * CLIP_SURVIVAL_SHARE
    assert played >= CLIP_SECONDS * CLIP_SURVIVAL_SHARE
    assert after[turns_before:] == [IDLE_REENGAGE_LINE]
    assert not any(ORDER_TURNS[1] in message for message in await workspace_messages(seeded_workspace, dispatch_room))

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert sum(call.cost_details["caller_turns"].values()) == 1


def caller_segments(transcripts: list[dict]) -> list[str]:
    segments = []
    heard = ""
    for event in transcripts:
        text = event["text"]
        words = text[len(heard) :].strip() if heard and text.startswith(heard) else text
        heard = text
        if event["caller"]:
            segments.append(words)
    return segments


@pytest.mark.echotalk
async def test_a_caller_who_talks_over_the_check_in_on_the_carrier_is_still_answered(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    finalized_call,
    provider_shape,
    speechkit_shape,
    provider_status,
):
    await provider_shape(script="orders", audible=True, audio_ms=ECHO_REPLY_MS)
    await speechkit_shape(chunks=300, audio="speech")
    caller_room = "e2e-echo-talkover"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "echo-talkover-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        answer_since = time.monotonic()
        await say.pcm(caller_phrase(), trailing_silence_s=ECHO_TRAILING_SILENCE_S)
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, ANSWER)
        assert any(ANSWER in transcript for transcript in seen)
        quiet_from = await line_settled(say.line, answer_since)

        started = await check_in_started(say.line, quiet_from)
        await asyncio.sleep(TALK_OVER_AT_S)
        caller_started = time.monotonic()
        await say.pcm(caller_phrase(), trailing_silence_s=ECHO_TRAILING_SILENCE_S)
        caller_finished = time.monotonic() - ECHO_TRAILING_SILENCE_S
        await asyncio.sleep(CLIP_SECONDS)
        clips = [
            (start, end)
            for start, end in audio_runs(tone_levels(say.line.heard_pcm, INJECTED_VOICE_HZ), floor=MARKER_RMS_FLOOR)
            if start >= started - PLAYOUT_SAMPLE_TOLERANCE_S
        ]
        answers = [
            (start, end)
            for start, end in audio_runs(tone_levels(say.line.heard_pcm, REPLY_VOICE_HZ), floor=MARKER_RMS_FLOOR)
            if start >= started
        ]
        assert clips, "check-in audio was not retained"
        played = clips[0][1] - clips[0][0]
        logger.info(f"talk-over tape: check-in played {played:.1f}s of {CLIP_SECONDS:.0f}s, {say.line.describe()}")
        provider = await provider_status()
        caller_transcripts = [event for event in provider["transcripts"] if event["caller"]]
        assert caller_transcripts and caller_transcripts[-1]["at"] >= caller_started
        replies = [
            reply
            for reply in provider["replies"]
            if reply["input_item_id"] == caller_transcripts[-1]["item_id"] and reply["completed"]
        ]
        assert replies
        logger.info(f"talk-over answer: {replies[-1]}")
        followup = replies[-1]["text"]
        assert is_meaningful_transcript(followup)
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, followup)
        messages = await workspace_messages(seeded_workspace, dispatch_room)
        provider = await provider_status()

    caller_transcripts = [event for event in provider["transcripts"] if event["caller"]]
    confirmations = [event["at"] for event in caller_transcripts if event["at"] >= caller_started]
    assert confirmations, "no non-echo caller transcript confirmed the interruption"
    assert caller_started - PLAYOUT_SAMPLE_TOLERANCE_S <= clips[0][1] <= caller_started + 0.9
    assert clips[0][1] < confirmations[0]
    assert confirmations[-1] <= caller_finished + CONFIRM_LAG_S
    assert answers, "the caller received no answer audio"
    assert answers[0][0] >= caller_finished - PLAYOUT_SAMPLE_TOLERANCE_S, "answer talked over the caller"
    answer_seconds = ECHO_REPLY_MS / 1000
    assert (
        answer_seconds * CLIP_SURVIVAL_SHARE <= answers[0][1] - answers[0][0] <= answer_seconds / CLIP_SURVIVAL_SHARE
    ), "the configured answer audio was not delivered"
    assert any(ORDER_TURNS[1] in message for message in messages)
    assert any(followup in transcript for transcript in seen)
    caller_index = next(i for i, message in enumerate(messages) if ORDER_TURNS[1] in message)
    assert any(followup in message for message in messages[caller_index + 1 :])
    caller_rows = [
        next((i for i, message in enumerate(messages) if words in message), -1)
        for words in caller_segments(provider["transcripts"])
    ]
    assert caller_rows and caller_rows[0] >= 0 and caller_rows == sorted(set(caller_rows))
    assert any(followup in message for message in messages[caller_rows[-1] + 1 :])

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert sum(call.cost_details["caller_turns"].values()) == len(caller_transcripts)


MONOLOGUE_TRAILING_SILENCE_S = 0.8
MONOLOGUE_ANSWER_TIMEOUT_S = 25
MONOLOGUE_ANSWER_AUDIO_TIMEOUT_S = 6


def caller_monologue() -> bytes:
    fixture = Path(__file__).parent / "hesitant-monologue.mp3"
    return decode_to_pcm(fixture.read_bytes())


@pytest.mark.monologue
async def test_a_hesitant_monologue_on_an_echoing_line_is_one_turn_answered_once_and_never_talked_over(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
    speechkit_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    await speechkit_shape(chunks=20, audio="speech")
    caller_room = "e2e-monologue"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "monologue-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        before = len(await call_assistant_transcripts(seeded_workspace, dispatch_room))
        assert before == 1
        speech_started = time.monotonic()
        await say.pcm(caller_monologue(), trailing_silence_s=MONOLOGUE_TRAILING_SILENCE_S)
        speech_ended = time.monotonic() - MONOLOGUE_TRAILING_SILENCE_S
        seen: list[str] = []
        for _ in range(MONOLOGUE_ANSWER_TIMEOUT_S * 2):
            seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
            if len(seen) > before:
                break
            await asyncio.sleep(0.5)
        answered_at = time.monotonic()
        for _ in range(MONOLOGUE_ANSWER_AUDIO_TIMEOUT_S * 10):
            if first_audible_at(say.line.heard, speech_ended) is not None:
                break
            await asyncio.sleep(0.1)
        runs = audio_runs(say.line.heard)
        during = [(s - speech_started, e - s) for s, e in runs if speech_started <= s <= speech_ended]
        first_audio = first_audible_at(tone_levels(say.line.heard_pcm, REPLY_VOICE_HZ), speech_ended, MARKER_RMS_FLOOR)
        logger.info(
            f"monologue tape: our audio during the caller's turn {[(round(at, 1), round(length, 2)) for at, length in during]}, "
            f"first audio after speech {round(first_audio - speech_ended, 2) if first_audio is not None else None}s, "
            f"answer transcript after {round(answered_at - speech_ended, 1)}s, {say.line.describe()}; "
            f"answer: {seen[before:]!r}"
        )

    assert len(seen) == before + 1
    assert is_meaningful_transcript(seen[-1]), "no meaningful answer was delivered"
    assert first_audio is not None, "answer transcript arrived without answer audio"
    assert during == []

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 1
    assert call.cost_details["caller_audio"]["transcripts"] == 1, "no caller words were recognized"


DIRECTED_CLIPS = {
    "hesitant-open-verb": (0, 1),
    "elderly-slow": (1, 2),
}
CARRIER_LEG_OPEN_VERB_GAP = (
    "the carrier leg's noise suppression lifts the detector's verdict on «Мы занимаемся…» from 0.72 to 0.98 "
    "at the rescore (0.975 at the first rung), so the model itself commits the fragment there; a single-clip "
    "effect of the suppressor, not a population shift (ten corpora through the leg move at most 0.6 pp, "
    "tune.py --condition via-leg); measured 2026-09-15 and 2026-09-17, see docs/quality.md"
)


class PrematureReplyError(AssertionError):
    pass


@pytest.mark.parametrize(
    "fixture_id",
    [
        pytest.param(
            "hesitant-open-verb",
            marks=pytest.mark.xfail(strict=True, reason=CARRIER_LEG_OPEN_VERB_GAP, raises=PrematureReplyError),
        ),
        "elderly-slow",
    ],
)
@pytest.mark.monologue
async def test_a_directed_caller_clip_is_not_cut_into_half_replies(
    fixture_id,
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
    speechkit_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    await speechkit_shape(chunks=20, audio="speech")
    tolerated_interjections, tolerated_caller_rows = DIRECTED_CLIPS[fixture_id]
    caller_room = f"e2e-clip-{fixture_id}"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        f"{fixture_id}-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        before = len(await call_assistant_transcripts(seeded_workspace, dispatch_room))
        assert before == 1
        speech_started = time.monotonic()
        await say.pcm(
            decode_to_pcm(ACTORS_BY_ID[fixture_id].clip.read_bytes()), trailing_silence_s=MONOLOGUE_TRAILING_SILENCE_S
        )
        speech_ended = time.monotonic() - MONOLOGUE_TRAILING_SILENCE_S
        seen: list[str] = []
        for _ in range(MONOLOGUE_ANSWER_TIMEOUT_S * 2):
            seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
            if len(seen) > before:
                break
            await asyncio.sleep(0.5)
        answered_at = time.monotonic()
        for _ in range(MONOLOGUE_ANSWER_AUDIO_TIMEOUT_S * 10):
            if first_audible_at(say.line.heard, speech_ended) is not None:
                break
            await asyncio.sleep(0.1)
        runs = audio_runs(say.line.heard)
        during = [(s - speech_started, e - s) for s, e in runs if speech_started <= s <= speech_ended]
        first_audio = first_audible_at(tone_levels(say.line.heard_pcm, REPLY_VOICE_HZ), speech_ended, MARKER_RMS_FLOOR)

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    caller_rows = call.cost_details["caller_audio"]["transcripts"]
    logger.info(
        f"{fixture_id}: our audio during the caller's turn "
        f"{[(round(at, 1), round(length, 2)) for at, length in during]}, first audio after speech "
        f"{round(first_audio - speech_ended, 2) if first_audio is not None else None}s, answer transcript after "
        f"{round(answered_at - speech_ended, 1)}s, turns={call.cost_details['caller_turns']} "
        f"rungs={call.cost_details['caller_turn_rungs']} resumed={call.cost_details['caller_resumed_after_commit']} "
        f"scores={call.cost_details['caller_eou_scores']} "
        f"{say.line.describe()}; answers: {seen[before:]!r}; caller rows: {caller_rows}"
    )

    assert say.line.echoed_frames > 0
    if len(during) > tolerated_interjections:
        raise PrematureReplyError(f"assistant interrupted the caller {len(during)} times")
    assert first_audio is not None, "answer transcript arrived without answer audio"
    assert len(seen) == before + 1
    assert is_meaningful_transcript(seen[-1]), "no meaningful answer was delivered"
    assert 1 <= caller_rows <= tolerated_caller_rows, "caller history is missing or fragmented"


GREETING_SETTLE_S = 3.0
SILENT_LISTEN_S = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD - 2.0
AFTER_THE_ANSWER_S = 5.0
UTTERANCE_MS = 2500
REPLY_ECHO_ANSWER_TIMEOUT_S = 15


def caller_utterance() -> bytes:
    fixture = Path(__file__).parent / "hesitant-monologue.mp3"
    return decode_to_pcm(fixture.read_bytes())[: SAMPLE_RATE * 2 * UTTERANCE_MS // 1000]


async def _wait_for_transcripts(call_assistant_transcripts, workspace, call_sid, count: int) -> list[str]:
    seen: list[str] = []
    for _ in range(REPLY_ECHO_ANSWER_TIMEOUT_S * 2):
        seen = await call_assistant_transcripts(workspace, call_sid)
        if len(seen) >= count:
            break
        await asyncio.sleep(0.5)
    return seen


@pytest.mark.replyecho
async def test_a_silent_caller_on_an_echoing_line_is_never_answered_as_if_they_spoke(
    dial_and_await_room,
    seeded_workspace,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    caller_room = "e2e-replyecho-silent"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "silent-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(SILENT_LISTEN_S)
        seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"reply-echo tape (silent caller): assistant said {seen!r}; {say.line.describe()}")

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 0
    assert len(seen) == 1


@pytest.mark.replyecho
async def test_one_utterance_on_an_echoing_line_is_one_turn_and_one_answer(
    dial_and_await_room,
    seeded_workspace,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    caller_room = "e2e-replyecho-once"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "one-utterance-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(GREETING_SETTLE_S)
        await say.pcm(caller_utterance(), trailing_silence_s=1.0)
        await _wait_for_transcripts(call_assistant_transcripts, seeded_workspace, dispatch_room, 2)
        await asyncio.sleep(AFTER_THE_ANSWER_S)
        seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"reply-echo tape (one utterance): assistant said {seen!r}; {say.line.describe()}")

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 1
    assert len(seen) == 2
