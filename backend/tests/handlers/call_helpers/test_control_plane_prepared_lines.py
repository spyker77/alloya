import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import grpc
import pytest
from sqlalchemy import select

from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.lines import (
    HOLD_REASSURE_LINE,
    PROVIDER_STALLED_LINE,
    ROUTE_ANNOUNCEMENT_LINE,
    TOOL_FILLER_LINES,
)
from src.infrastructure import speechkit
from src.infrastructure.speechkit import SPOKEN_LINES, SpokenLineKey, StreamingSynthesisUsage, SynthesizedSpeech
from src.models.cost_event import CostEvent
from src.schemas.call import TeammateRef
from src.services.cost_tracking import CostService
from tests.e2e.fake_speechkit import RETRY_AUDIO_CHUNKS, FakeSynthesizer, FaultingSynthesizer
from tests.handlers._parity import LEG_IDS, LEGS

LINE = TOOL_FILLER_LINES[0]
RECORD_COST = CostService.record_cost


def _counting_synth(monkeypatch):
    calls: list[str] = []

    async def synth(text, voice, role, sample_rate, timeout, usage):
        calls.append(text)
        pcm = text.encode() * 4
        usage.attempts.append(StreamingSynthesisUsage(len(text), len(pcm), True))
        return SynthesizedSpeech(pcm, ())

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
    assert announcement not in calls
    assert calls.count(LINE) == 1
    assert calls.count(HOLD_REASSURE_LINE) == 1
    assert calls.count(PROVIDER_STALLED_LINE) == 1
    config = h.assistant_config
    key = SpokenLineKey(LINE, config.voice.value, config.amplua.value, h._cp_audio_rate)
    assert SPOKEN_LINES.get(key) is not None

    played = await h._cp_synthesize_line(LINE, config)

    assert played is SPOKEN_LINES.get(key)
    assert calls.count(LINE) == 1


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


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("outcome", ["retry", "failure", "cancel"])
async def test_auxiliary_synthesis_persists_each_attempt_without_rebilling_cache(
    make_leg,
    outcome,
    lifecycle_leg,
    test_user,
    db_session,
    start_synthesizer,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.assistant_config = h.assistant_config.model_copy(update={"workspace_id": test_user.workspace_id})
    if leg.name == "telephony":
        h.call_id = str(h.call.id)
    monkeypatch.setattr(CostService, "record_cost", staticmethod(RECORD_COST))
    entered, closed = asyncio.Event(), asyncio.Event()

    class PendingSynthesizer(FakeSynthesizer):
        async def UtteranceSynthesis(self, request, context):
            self.requests.append(request)
            entered.set()
            try:
                await asyncio.Event().wait()
                yield
            finally:
                closed.set()

    service = await start_synthesizer(
        PendingSynthesizer()
        if outcome == "cancel"
        else FaultingSynthesizer(1, 1 if outcome == "retry" else 2, grpc.StatusCode.UNAVAILABLE)
    )
    monkeypatch.setattr(control_plane, "synthesize_timed_line", speechkit.synthesize_timed_line)
    task = asyncio.create_task(h._cp_synthesize_line(LINE, h.assistant_config))
    try:
        if outcome == "cancel":
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closed.wait(), 1)
            speech = None
        else:
            speech = await task
        if outcome == "retry":
            assert speech.data == b"".join(RETRY_AUDIO_CHUNKS)
            assert await h._cp_synthesize_line(LINE, h.assistant_config) is speech
        else:
            assert speech is None
            assert SPOKEN_LINES.get(h._cp_spoken_line_key(LINE, h.assistant_config)) is None
        await h._cp_drain_costs()
        rows = (
            (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
            .scalars()
            .all()
        )
        rows.sort(key=lambda row: row.detail["attempt"])
        assert len(rows) == len(service.requests) == (1 if outcome == "cancel" else 2)
        assert all(row.category == CostCategoryEnum.SPEECH_SYNTHESIS for row in rows)
        assert all(row.call_id == h._cp_cost_call_id for row in rows)
        assert [row.detail["cost_known"] for row in rows] == (
            [False, True] if outcome == "retry" else [False] * len(rows)
        )
        assert all(row.detail["submitted_characters"] == len(LINE) for row in rows)
        assert rows[0].detail["received_bytes"] == (0 if outcome == "cancel" else len(RETRY_AUDIO_CHUNKS[0]))
        unknown = [row for row in rows if not row.detail["cost_known"]]
        assert all(row.detail["provider_amount"] is None and row.detail["estimated"] for row in unknown)
        assert all(not row.detail["reconciled_zero"] for row in unknown)
        if outcome == "retry":
            assert rows[1].detail["usage"]["synthesis_request"] == 1
        assert not h.state.messages
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_auxiliary_synthesis_rejected_or_unsubmitted_input_has_no_cost(
    make_leg, lifecycle_leg, test_user, db_session, monkeypatch
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.assistant_config = h.assistant_config.model_copy(update={"workspace_id": test_user.workspace_id})
    if leg.name == "telephony":
        h.call_id = str(h.call.id)
    monkeypatch.setattr(CostService, "record_cost", staticmethod(RECORD_COST))

    def unavailable():
        raise RuntimeError("No transport")

    monkeypatch.setattr(speechkit, "tts_channel", unavailable)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", speechkit.synthesize_timed_line)
    assert await h._cp_synthesize_line("...", h.assistant_config) is None
    assert await h._cp_synthesize_line(LINE, h.assistant_config) is None
    await h._cp_drain_costs()
    assert (
        not (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
