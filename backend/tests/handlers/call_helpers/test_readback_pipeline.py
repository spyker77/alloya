from unittest.mock import AsyncMock

import pytest

from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.readback import missing_readbacks, retained_assistant_speech
from src.infrastructure.speechkit import SpeechWord
from tests._transcript import clip_recognizer
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS, _assert_lifecycle_history
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event

BOOK_ARGS = {"service_id": 42, "datetime": "2026-05-01T11:00:00", "phone": "+79991234567"}
READ_BACK = "Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?"


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("delivery", ["complete", "interrupted", "unheard"])
async def test_readback_uses_only_the_speech_retained_by_playback(
    make_leg,
    delivery,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    recognition = clip_recognizer((SpeechWord("Записываю:", 0, 200), SpeechWord("телефон", 200, 400)))
    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognition)
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_readback"}})
    if delivery != "unheard":
        await _lifecycle_event(leg, _lifecycle_audio("resp_readback"))
    h.clock.advance(0.5 if delivery == "interrupted" else 1.1)
    if delivery == "interrupted":
        await h._cp_leg_speech_started()
    await _lifecycle_event(leg, _lifecycle_done("resp_readback", READ_BACK))
    await h._cp_drain_history()
    await h._cp_drain_costs()

    stored = retained_assistant_speech(h.state.messages)
    expected = {"complete": READ_BACK, "interrupted": "Записываю: телефон", "unheard": ""}[delivery]
    assert stored == expected
    assert missing_readbacks(BOOK_ARGS, stored) == ([] if delivery == "complete" else ["phone", "datetime"])
    assert [m.interrupted for m in h.state.messages] == ([] if delivery == "unheard" else [delivery == "interrupted"])
    if delivery == "interrupted":
        pcm, rate, usage = recognition.call_args.args
        assert len(pcm) == rate
        assert usage.completed and usage.sent_bytes == len(pcm)
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )
