import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from tests.handlers._parity import LEG_IDS, LEGS

from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.lines import (
    HOLD_REASSURE_LINE,
    PROVIDER_STALLED_LINE,
    ROUTE_ANNOUNCEMENT_LINE,
    TOOL_FILLER_LINES,
)
from src.infrastructure.speechkit import SPOKEN_LINES, SpokenLineKey, SynthesizedSpeech
from src.schemas.call import TeammateRef

LINE = TOOL_FILLER_LINES[0]


def _counting_synth(monkeypatch):
    calls: list[str] = []

    async def synth(text, voice, role, sample_rate, timeout):
        calls.append(text)
        return SynthesizedSpeech(text.encode() * 4, ())

    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    record = AsyncMock()
    monkeypatch.setattr(control_plane.CostService, "record_cost", record)
    return calls, record


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_the_second_play_of_a_line_neither_synthesizes_nor_bills(make_leg, monkeypatch):
    h = make_leg().h
    calls, record = _counting_synth(monkeypatch)

    first = await h._cp_synthesize_line(LINE, h.assistant_config)
    second = await h._cp_synthesize_line(LINE, h.assistant_config)
    await asyncio.gather(*h._cp_cost_tasks)

    assert first is second
    assert calls == [LINE]
    assert record.await_count == 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_session_ack_prepares_the_lines_a_call_can_reach_once_per_config(make_leg, monkeypatch):
    h = make_leg().h
    calls, _ = _counting_synth(monkeypatch)
    teammate = TeammateRef(assistant_id=uuid4(), name="Марина", specialty="записи")
    h.assistant_config.teammates = [teammate]
    h._cp_fire_pending_post_swap_reply = AsyncMock()

    await h._cp_on_session_updated()
    await h._cp_on_session_updated()
    await asyncio.gather(*h._caller_side_tasks)

    announcement = ROUTE_ANNOUNCEMENT_LINE.format(name="Марина")
    assert calls.count(announcement) == 1
    assert calls.count(LINE) == 1
    assert calls.count(HOLD_REASSURE_LINE) == 1
    assert calls.count(PROVIDER_STALLED_LINE) == 1
    config = h.assistant_config
    key = SpokenLineKey(announcement, config.voice.value, config.amplua.value, h._cp_audio_rate)
    assert SPOKEN_LINES.get(key) is not None

    played = await h._cp_synthesize_line(announcement, config)

    assert played is SPOKEN_LINES.get(key)
    assert calls.count(announcement) == 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_warming_bills_every_line_it_synthesizes_and_a_later_play_bills_nothing_more(make_leg, monkeypatch):
    h = make_leg().h
    calls, record = _counting_synth(monkeypatch)
    lines = h._cp_spoken_lines_to_warm(h.assistant_config)

    await h._cp_warm_spoken_lines(h.assistant_config)
    await asyncio.gather(*h._cp_cost_tasks)
    warmed = record.await_count

    await h._cp_synthesize_line(LINE, h.assistant_config)
    await asyncio.gather(*h._cp_cost_tasks)

    assert calls == list(lines)
    assert warmed == len(lines) == record.await_count


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_line_the_call_cannot_reach_is_synthesized_and_billed_every_time(make_leg, monkeypatch):
    h = make_leg().h
    calls, record = _counting_synth(monkeypatch)
    answer = "Балаяж стоит шесть тысяч рублей."

    first = await h._cp_synthesize_line(answer, h.assistant_config)
    second = await h._cp_synthesize_line(answer, h.assistant_config)
    await asyncio.gather(*h._cp_cost_tasks)

    assert first is not second
    assert calls == [answer, answer]
    assert record.await_count == 2
    assert SPOKEN_LINES.get(h._cp_spoken_line_key(answer, h.assistant_config)) is None
