import asyncio

import pytest

from src.ai.conversation_turn import ConversationTurn
from src.enums.telephony import CallerIntentEnum, ControlAction
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import (
    ASIDE_CHECK_DELAY_S,
    CLIP_RESUME_WINDOW_S,
    CutClip,
    WordlessReasonEnum,
)
from src.handlers.call_helpers.lines import ASIDE_CHECK_LINE
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum, TurnVerdictEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from tests.handlers._factories import DrivenClock, native_response_created
from tests.handlers._parity import LEG_IDS, LEGS

pytestmark = pytest.mark.usefixtures("silent_line_synthesis", "no_idle_echo_tail", "parity_boundaries")


WORDS = (
    SpeechWord("Балаяж", 0, 500),
    SpeechWord("стоит", 500, 900),
    SpeechWord("шесть", 900, 1300),
    SpeechWord("тысяч", 1300, 1700),
)
TEXT = "Балаяж стоит шесть тысяч"


def _speech(rate: int) -> SynthesizedSpeech:
    return SynthesizedSpeech(bytes(range(256)) * (rate * 2 * 1700 // 1000 // 256), WORDS)


def _stop_after(h, waits: int):
    seen = 0

    async def on_wait(seconds):
        nonlocal seen
        seen += 1
        if seen == waits:
            h._cp_stop_self_speech()

    return on_wait


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("recognition_first", [False, True])
async def test_livetts_noise_retraction_finishes_the_same_heard_reply(make_leg, recognition_first, monkeypatch):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    speech = SynthesizedSpeech(_speech(h._cp_audio_rate).data, ())
    release = asyncio.Event()
    started = asyncio.Event()

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        started.set()
        await release.wait()
        yield WORDS[:1]
        usage.completed = True

    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    began = h.clock.now()

    async def interrupt(seconds):
        if h.clock.now() - began >= 0.6:
            h._cp_stop_self_speech()

    h.clock.on_wait = interrupt
    assert not await h._cp_play_prepared_reengagement(
        TEXT,
        speech,
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    await asyncio.wait_for(started.wait(), 1)
    cut = h._cp_cut_clip
    assert cut is not None
    offset = cut.played_ms * h._cp_audio_rate // 1000 * 2
    initial_offset = cut.origin.history.audio_offset_ms
    delivered = len(leg.audio_bytes())
    if recognition_first:
        release.set()
        assert await leg.assistant_lines() == [WORDS[0].text]
    h.clock.on_wait = None
    h._cp_on_caller_turn()
    await h._cp_drop_wordless_caller_turn(WordlessReasonEnum.EMPTY)
    await asyncio.gather(*h._caller_side_tasks)
    release.set()
    assert await leg.assistant_lines() == [TEXT]
    resumed = leg.audio_bytes()[delivered:]
    if leg.name == "web":
        assert resumed == speech.data[offset:]
    else:
        assert resumed == lin2ulaw(speech.data[offset:])
    assert cut.origin.history.audio_offset_ms == initial_offset
    assert cut.origin.history.interrupted is False
    assert h._cp_compensations[CompensationEnum.CLIP_RESUMED.value] == 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wordless_barge_resumes_audio_without_duplicating_the_transcript(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    speech = _speech(h._cp_audio_rate)
    played: list[tuple[str, int]] = []
    original = h._cp_play_pcm

    async def recording(pcm, rate, text, origin, source):
        played.append((text, len(pcm.data)))
        return await original(pcm, rate, text, origin, source)

    h._cp_play_pcm = recording
    h.clock.on_wait = _stop_after(h, 3)
    first = await h._cp_play_prepared_reengagement(
        TEXT,
        speech,
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    cut = h._cp_cut_clip

    assert first is False
    assert cut is not None
    assert 0 < cut.played_ms < 1700
    h.clock.on_wait = None
    h._cp_on_caller_turn()
    await h._cp_drop_wordless_caller_turn(WordlessReasonEnum.EMPTY)
    await asyncio.gather(*h._caller_side_tasks)

    assert h._cp_cut_clip is None
    assert len(played) == 2
    assert played[1] == (TEXT, len(speech.data))
    assert h._cp_compensations[CompensationEnum.CLIP_RESUMED.value] == 1
    lines = await leg.assistant_lines()
    assert lines == [TEXT]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cut_clip_is_forgotten_by_a_real_turn_a_new_clip_or_the_window(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    speech = _speech(h._cp_audio_rate)
    origin = ResponseOrigin(h._cp_tool_generation(), 0, h._cp_tools, ResponsePurposeEnum.ANSWER)
    cut = CutClip(speech, TEXT, 700, HeardSourceEnum.OFF_BAND_ANSWER, origin, h.clock.now(), 0)

    h._cp_cut_clip = cut
    h.clock.advance(CLIP_RESUME_WINDOW_S + 0.1)
    assert h._cp_take_cut_clip() is None
    assert h._cp_cut_clip is None

    h._cp_cut_clip = cut
    await h._cp_play_prepared_reengagement(
        "Секунду.",
        SynthesizedSpeech(b"\x00\x02" * 400, (SpeechWord("Секунду.", 0, 50),)),
        h._cp_caller_turns,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )
    assert h._cp_cut_clip is None

    h._cp_cut_clip = CutClip(speech, TEXT, 1700, HeardSourceEnum.OFF_BAND_ANSWER, origin, h.clock.now(), 0)
    await h._cp_drop_wordless_caller_turn(WordlessReasonEnum.EMPTY)
    await asyncio.gather(*h._caller_side_tasks)
    assert h._cp_compensations[CompensationEnum.CLIP_RESUME_SKIPPED.value] == 1


async def _aside(h):
    outcome = ConversationTurn(
        action=ControlAction.STAY,
        actions=[],
        intent=CallerIntentEnum.ASIDE,
        speech="",
    ).outcome()
    origin = h._cp_response_origins[h._cp_active_response_id]
    origin.control = outcome
    await h._cp_apply_control_tail(False, False, TurnVerdictEnum.EMPTY, "", origin)
    return outcome


def _sent_types(leg) -> list[str]:
    return [provider_event(c.args[0]).get("type") for c in leg.h.provider_ws.send.await_args_list]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_native_aside_cuts_the_reply_owes_nothing_and_checks_in_once(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    await h._cp_on_response_created(native_response_created(h, "resp_aside_1"))
    turn = h._cp_caller_turns
    h.turn.response_in_flight = True
    h.turn.last_assistant_item = "item_aside"
    h.turn.audio_forwarded = True
    outcome = await _aside(h)

    assert outcome.intent is CallerIntentEnum.ASIDE
    assert h.debt.answered_turn == turn
    assert h._cp_compensations[CompensationEnum.ASIDE_HELD.value] == 1
    assert "conversation.item.truncate" in _sent_types(leg) or h.turn.condemn_response
    await asyncio.sleep(0)
    await asyncio.gather(*h._caller_side_tasks)
    assert (await leg.assistant_lines())[-1:] == [ASIDE_CHECK_LINE]
    assert h._cp_compensations[CompensationEnum.ASIDE_CHECK_IN.value] == 1

    h._cp_on_caller_turn()
    await h._cp_on_response_created(native_response_created(h, "resp_aside_2"))
    await _aside(h)
    await asyncio.gather(*h._caller_side_tasks)
    assert h._cp_compensations[CompensationEnum.ASIDE_CHECK_IN.value] == 1
    assert h._cp_compensations[CompensationEnum.ASIDE_HELD.value] == 2


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_native_aside_check_in_yields_to_a_caller_who_speaks_first(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    await h._cp_on_response_created(native_response_created(h, "resp_aside"))
    waits: list[float] = []

    async def speak_before_the_check(seconds):
        if seconds == ASIDE_CHECK_DELAY_S:
            waits.append(seconds)
            h._cp_on_caller_turn()

    h.clock.on_wait = speak_before_the_check
    await _aside(h)
    await asyncio.gather(*h._caller_side_tasks)

    assert waits == [ASIDE_CHECK_DELAY_S]
    assert await leg.assistant_lines() == []
    assert CompensationEnum.ASIDE_CHECK_IN.value not in h._cp_compensations
