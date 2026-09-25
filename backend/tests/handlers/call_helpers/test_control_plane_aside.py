import asyncio
from unittest.mock import AsyncMock

import orjson
import pytest

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction
from src.ai.control import ControlOutcome
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import (
    ASIDE_CHECK_DELAY_S,
    CLIP_RESUME_WINDOW_S,
    CutClip,
    WordlessReasonEnum,
    resume_point,
)
from src.handlers.call_helpers.lines import ASIDE_CHECK_LINE
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from tests.handlers._factories import DrivenClock
from tests.handlers._parity import LEG_IDS, LEGS, TEAM_LEG_IDS, TEAM_LEGS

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


def test_the_resume_point_starts_at_the_word_being_spoken_when_the_clip_was_cut():
    speech = _speech(8000)

    text, rest = resume_point(speech, 1000, 8000)

    assert text == "шесть тысяч"
    assert rest.words == (SpeechWord("шесть", 0, 400), SpeechWord("тысяч", 400, 800))
    assert rest.data == speech.data[900 * 8000 * 2 // 1000 :]
    assert resume_point(speech, 1700, 8000) is None
    assert resume_point(speech, 0, 8000)[0] == TEXT


def _stop_after(h, waits: int):
    seen = 0

    async def on_wait(seconds):
        nonlocal seen
        seen += 1
        if seen == waits:
            h._cp_stop_self_speech()

    return on_wait


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wordless_barge_resumes_the_cut_clip_from_the_cut_word(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    speech = _speech(h._cp_audio_rate)
    played: list[tuple[str, int]] = []
    original = h._cp_play_pcm

    async def recording(pcm, rate, text, origin, source, continuation):
        played.append((text, len(pcm.data)))
        return await original(pcm, rate, text, origin, source, continuation)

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
    expected_text, expected_rest = resume_point(speech, cut.played_ms, h._cp_audio_rate)
    assert played[1] == (expected_text, len(expected_rest.data))
    assert h._cp_compensations[CompensationEnum.CLIP_RESUMED.value] == 1
    lines = await leg.assistant_lines()
    assert lines[-1] == expected_text


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cut_clip_is_forgotten_by_a_real_turn_a_new_clip_or_the_window(make_leg):
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    speech = _speech(h._cp_audio_rate)
    cut = CutClip(speech, TEXT, 700, HeardSourceEnum.OFF_BAND_ANSWER, ResponsePurposeEnum.ANSWER, h.clock.now(), 0, 0)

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

    h._cp_cut_clip = CutClip(
        speech, TEXT, 1700, HeardSourceEnum.OFF_BAND_ANSWER, ResponsePurposeEnum.ANSWER, h.clock.now(), 0, 0
    )
    await h._cp_drop_wordless_caller_turn(WordlessReasonEnum.EMPTY)
    await asyncio.gather(*h._caller_side_tasks)
    assert h._cp_compensations[CompensationEnum.CLIP_RESUME_SKIPPED.value] == 1


def _aside(monkeypatch):
    outcome = ControlOutcome(ControlAction.STAY, None, None, intent=CallerIntentEnum.ASIDE)
    monkeypatch.setattr(control_plane, "decide_action", AsyncMock(return_value=outcome))
    return outcome


def _sent_types(leg) -> list[str]:
    return [orjson.loads(c.args[0]).get("type") for c in leg.h.provider_ws.send.await_args_list]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_an_aside_verdict_cuts_the_reply_owes_nothing_and_checks_in_once(make_leg, monkeypatch):
    _aside(monkeypatch)
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    turn = h._cp_caller_turns
    h.turn.response_in_flight = True
    h.turn.last_assistant_item = "item_aside"
    h.turn.audio_forwarded = True
    messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="Маш, подожди, я на телефоне")]

    outcome = await h._run_control(messages, False)

    assert outcome.intent is CallerIntentEnum.ASIDE
    assert h.debt.answered_turn == turn
    assert h._cp_compensations[CompensationEnum.ASIDE_HELD.value] == 1
    assert "conversation.item.truncate" in _sent_types(leg) or h.turn.condemn_response
    await asyncio.sleep(0)
    await asyncio.gather(*h._caller_side_tasks)
    assert (await leg.assistant_lines())[-1:] == [ASIDE_CHECK_LINE]
    assert h._cp_compensations[CompensationEnum.ASIDE_CHECK_IN.value] == 1

    h._cp_on_caller_turn()
    await h._run_control(messages, False)
    await asyncio.gather(*h._caller_side_tasks)
    assert h._cp_compensations[CompensationEnum.ASIDE_CHECK_IN.value] == 1
    assert h._cp_compensations[CompensationEnum.ASIDE_HELD.value] == 2


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_aside_check_in_yields_to_a_caller_who_speaks_first(make_leg, monkeypatch):
    _aside(monkeypatch)
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    waits: list[float] = []

    async def speak_before_the_check(seconds):
        waits.append(seconds)
        h._cp_on_caller_turn()

    h.clock.on_wait = speak_before_the_check
    await h._run_control([MessageInput(speaker=SpeakerEnum.CALLER, content="Не трогай, положи на место")], False)
    await asyncio.gather(*h._caller_side_tasks)

    assert waits == [ASIDE_CHECK_DELAY_S]
    assert await leg.assistant_lines() == []
    assert CompensationEnum.ASIDE_CHECK_IN.value not in h._cp_compensations


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
async def test_parity_an_aside_on_a_team_drops_the_held_reply_without_releasing_it(make_leg, monkeypatch):
    _aside(monkeypatch)
    leg = make_leg()
    h = leg.h
    h.clock = DrivenClock()
    h._cp_on_caller_turn()
    h.turn.routing_pending = True
    h.turn.held_item = "item_held"
    h.turn.held_deltas = ["QUJD"]
    h.turn.last_assistant_item = "item_held"

    await h._run_control([MessageInput(speaker=SpeakerEnum.CALLER, content="Маш, подожди, я на телефоне")], False)
    await asyncio.gather(*h._caller_side_tasks)

    assert h.turn.routing_pending is False
    assert h.turn.held_deltas == []
    assert "conversation.item.truncate" in _sent_types(leg)
    assert leg.reply_driven() is False
    assert h.debt.answered_turn == h._cp_caller_turns
