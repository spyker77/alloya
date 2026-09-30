import asyncio
import base64
import struct
from dataclasses import replace
from unittest.mock import Mock

import orjson
import pytest

from src.enums.assistant import VoiceEngineEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.caller_replay import CallerReplay, ReplaySettlement
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, CallerTurnState, ForwardCallerAudio
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.pcm_audio import PcmResampler, lin2ulaw, ulaw2lin
from src.handlers.call_helpers.provider import withdraw_directive
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.state import ANSWER_SOURCES
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.handlers.web_call import WebCallHandler
from src.infrastructure import transcription
from src.infrastructure.speechkit import SpeechWord
from tests.handlers._simulation import (
    CARRIER_RATE,
    FRAME_SECONDS,
    LEGS,
    OPEN_FINDINGS,
    PROVIDER_RATE,
    EngineEnd,
    NativeRecognition,
    NativeWorld,
    ProviderLink,
    SimulatedLoop,
    SimulatedOutage,
    SimulationStalled,
    World,
    check_native,
    make_scenario,
    simulate,
    simulate_engine,
    telephony_handler,
    web_handler,
)

SEEDS_PER_BLOCK = 50
BLOCKS = 4
RECONNECT_SEEDS = [
    ("web", 3608),
    ("web", 4206),
]
TEARDOWN_WRITE_SEEDS = [("telephony", 10216)]
GIVE_UP_SEEDS = [("telephony", 1052)]
GIVE_UP_ON_A_LIVE_SESSION_SEEDS = [("web", 10216)]
CUT_LINE_SEEDS = [("telephony", 28120)]
WEB_END_SEEDS = [("web", 8671)]
REISSUE_SEEDS = [("telephony", 1601), ("telephony", 4849), ("telephony", 12673), ("web", 55723)]
NARRATION_SEEDS = [("web", 41), ("telephony", 41)]
OFF_BAND_CLAIM_SEEDS = [("web", 10), ("telephony", 10)]
YIELD_SEEDS = [("web", 34)]
COALESCED_REQUEST_SEEDS = [
    ("web", 34),
    ("web", 320),
    ("web", 925),
    ("telephony", 34),
    ("telephony", 925),
    ("telephony", 949),
]
CONTINUED_SPEECH_SEEDS = [("telephony", 4798)]
NATIVE_TRAJECTORIES = [
    ("telephony", 3314),
    ("web", 5189),
    ("telephony", 5189),
    ("web", 6476),
    ("telephony", 6476),
    ("web", 8447),
    ("telephony", 8447),
]


def _restore_idle_forwarding(monkeypatch):
    caller_audio = CallerTurnEngine.caller_audio

    def with_idle(self, pcm, rate):
        if self.state is CallerTurnState.LISTENING:
            return [ForwardCallerAudio((pcm,), rate, 0), *self.tick()]
        return caller_audio(self, pcm, rate)

    monkeypatch.setattr(CallerTurnEngine, "caller_audio", with_idle)


def test_a_native_second_pass_finishes_with_continuous_idle_microphone_input():
    outcome = simulate(320, "telephony", True)

    assert outcome.knowledge["narration_heard"] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), COALESCED_REQUEST_SEEDS)
def test_coalesced_requests_do_not_silence_the_answer_after_a_lookup(leg, seed):
    assert simulate(seed, leg, False).violations == []


@pytest.mark.parametrize(("leg", "seed"), COALESCED_REQUEST_SEEDS)
def test_a_coalesced_request_seed_still_silences_the_answer_when_the_engine_ignores_coalescing(leg, seed, monkeypatch):
    monkeypatch.setattr(YandexRealtimeProvider, "coalesces_reply_requests", False)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"narration_unanswered_after_a_lost_request"}


@pytest.mark.parametrize("seed", [780, 9983])
def test_unconfirmed_carrier_continuation_cannot_release_the_previous_answer(seed):
    outcome = simulate(seed, "telephony", False)

    assert outcome.violations == []


def test_simulation_never_opens_live_interruption_recognition(monkeypatch):
    open_stream = Mock(side_effect=AssertionError("Simulation opened live recognition"))
    monkeypatch.setattr(control_plane, "transcribe_clip", transcription.transcribe_clip)
    monkeypatch.setattr(transcription, "get_speech_transcriber", open_stream)

    outcome = simulate(780, "telephony", False)

    open_stream.assert_not_called()
    assert outcome.violations == []


def test_a_cancelled_second_pass_leaves_only_the_lookup_if_partial_audio_counts_as_an_answer(monkeypatch):
    _restore_idle_forwarding(monkeypatch)
    assert [v for v in simulate(320, "telephony", True).violations if v.kind not in OPEN_FINDINGS] == []
    process = control_plane.process_response_output

    async def cancellation_ignored(*args, **kwargs):
        return replace(await process(*args, **kwargs), status=control_plane.CompletionStatusEnum.COMPLETED)

    monkeypatch.setattr(control_plane, "process_response_output", cancellation_ignored)
    outcome = simulate(320, "telephony", True)

    assert {v.kind for v in outcome.violations if v.kind not in OPEN_FINDINGS} == {"narration_unanswered"}


@pytest.mark.parametrize("seed", [20387, 21778, 21873, 21896, 22063, 22695, 24026, 24683])
def test_delayed_and_overlapping_caller_words_reach_history(seed):
    outcome = simulate(seed, "telephony", False)

    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("block", range(BLOCKS))
def test_seeded_calls_keep_every_invariant(leg, block):
    seeds = range(block * SEEDS_PER_BLOCK, (block + 1) * SEEDS_PER_BLOCK)

    broken = {
        seed: violations
        for seed in seeds
        if (violations := [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS])
    }

    assert broken == {}


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_still_loses_the_caller_without_the_replay(leg, seed, monkeypatch):
    monkeypatch.setattr(CallerReplay, "segments", lambda replay: [])

    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken != []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_still_loses_the_row_when_rows_are_written_inline(leg, seed, monkeypatch):
    async def written_by_the_caller(handler, write):
        await write

    monkeypatch.setattr(ControlPlaneMixin, "_cp_owned_history_write", written_by_the_caller)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"transcript_divergence"}


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_ON_A_LIVE_SESSION_SEEDS)
def test_a_session_given_up_after_its_reconnect_was_adopted_is_not_given_up_between_sessions(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.compensations[CompensationEnum.SESSION_ABANDONED] == 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_still_abandons_the_call_when_the_replaced_session_stays_attached(leg, seed, monkeypatch):
    async def kept_attached(handler):
        return None

    monkeypatch.setattr(ControlPlaneMixin, "_cp_detach_replaced_session", kept_attached)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"gave_up_during_reconnect"}


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_still_cuts_our_line_when_a_provider_drop_finalizes_at_once(leg, seed, monkeypatch):
    async def finalized_at_once(handler):
        await handler.finalize_call_once()

    monkeypatch.setattr(CallWebSocketHandler, "_cp_on_receive_fatal", finalized_at_once)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"cut_own_line"}


@pytest.mark.parametrize(("leg", "seed"), WEB_END_SEEDS)
def test_a_web_end_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), WEB_END_SEEDS)
def test_a_web_end_seed_still_loses_the_callers_words_when_a_provider_close_ends_the_call_silently(
    leg,
    seed,
    monkeypatch,
):
    monkeypatch.setattr(WebCallHandler, "_cp_on_receive_fatal", ControlPlaneMixin._cp_on_receive_fatal)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"caller_words_lost"}


@pytest.mark.parametrize(("leg", "seed"), REISSUE_SEEDS)
def test_a_reissue_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), REISSUE_SEEDS)
def test_a_reissue_seed_still_duplicates_the_callers_words_when_every_transcript_looks_committed(
    leg,
    seed,
    monkeypatch,
):
    _restore_idle_forwarding(monkeypatch)
    settled = CallerReplay.settled

    def always_committed(replay):
        settlement = settled(replay)
        if settlement.consumed_speech_seconds is None:
            return ReplaySettlement(0.0, settlement.available_speech_seconds, settlement.ambiguous)
        return settlement

    monkeypatch.setattr(CallerReplay, "settled", always_committed)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"caller_words_duplicated"}


def _never_continues(handler: ControlPlaneMixin) -> bool:
    handler.turn.take_reply_request()
    return False


def _a_lookup_is_an_answer(world: World, label: str) -> bool:
    return world.clips[label] in ANSWER_SOURCES if label in world.clips else True


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_keeps_every_invariant(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.knowledge["narration_heard"] >= 1
    assert outcome.compensations[CompensationEnum.PROVIDER_CONTINUED_TURN] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_leaves_the_caller_with_only_the_lookup_when_max_answer_is_condemned(
    leg,
    seed,
    monkeypatch,
):
    monkeypatch.setattr(ControlPlaneMixin, "_cp_provider_continues_its_turn", _never_continues)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"narration_unanswered"}


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_would_read_as_a_double_answer_if_the_lookup_counted_as_one(leg, seed, monkeypatch):
    monkeypatch.setattr(World, "is_answer", _a_lookup_is_an_answer)

    kinds = {v.kind for v in simulate(seed, leg, False).violations}

    assert "double_answer" in kinds


@pytest.mark.parametrize(("leg", "seed"), OFF_BAND_CLAIM_SEEDS)
def test_an_off_band_claim_seed_keeps_every_invariant(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.knowledge["our_answer_heard"] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), OFF_BAND_CLAIM_SEEDS)
def test_an_off_band_claim_seed_lets_max_speak_after_our_answer_when_ours_claims_nothing(leg, seed, monkeypatch):
    monkeypatch.setattr(
        ControlPlaneMixin,
        "_cp_off_band_turn",
        property(lambda handler: -1, lambda handler, turn: None),
    )

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert "answer_over_ours" in broken


@pytest.mark.parametrize(("leg", "seed"), YIELD_SEEDS)
def test_a_yield_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), YIELD_SEEDS)
def test_a_yield_seed_plays_our_answer_after_max_answer_when_ours_does_not_yield(leg, seed, monkeypatch):
    monkeypatch.setattr(ControlPlaneMixin, "_cp_provider_spoke_since", lambda handler, moment: False)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"ours_over_an_answer"}


@pytest.mark.parametrize(("leg", "seed"), CONTINUED_SPEECH_SEEDS)
def test_continued_carrier_speech_keeps_the_callers_next_words(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.violations == []


def test_a_fresh_simulated_provider_hears_replayed_words_independently():
    loop = SimulatedLoop()
    try:
        world = World(make_scenario(4798, "telephony"), loop)
        world.frame_starts = [index * FRAME_SECONDS for index in range(50)]
        world.spoken = [(0.0, 0.5, "девять"), (0.5, 1.0, "десять")]
        first, fresh = ProviderLink(world), ProviderLink(world)
        first.buffered.update(range(1, 26))
        assert world.take_heard_words(first) == "девять"
        fresh.buffered.update(range(1, 51))
        assert world.take_heard_words(fresh) == "девять десять"
        first.buffered.update(range(26, 51))
        assert world.take_heard_words(first) == "десять"
        fresh.buffered.update(range(1, 51))
        assert world.take_heard_words(fresh) == ""
    finally:
        loop.close()


NOOP = '{"type":"simulation.noop"}'
DRAW_SEEDS = range(8)


def _content_draws(seed: int, leg: str, monkeypatch, noop: bool) -> tuple[list, list]:
    faults, lengths = [], []
    draw_fault, reply_ms, send = World.draw_fault, World.reply_ms, EngineEnd.send

    def recorded_fault(world):
        faults.append(draw_fault(world))
        return faults[-1]

    def recorded_length(world):
        lengths.append(reply_ms(world))
        return lengths[-1]

    async def send_after_a_noop(end, message):
        await send(end, NOOP)
        await send(end, message)

    with monkeypatch.context() as patched:
        patched.setattr(World, "draw_fault", recorded_fault)
        patched.setattr(World, "reply_ms", recorded_length)
        if noop:
            patched.setattr(EngineEnd, "send", send_after_a_noop)
        simulate(seed, leg, False)
    return faults, lengths


@pytest.mark.parametrize("leg", LEGS)
def test_an_added_provider_message_leaves_faults_and_reply_lengths_where_they_were(leg, monkeypatch):
    compared = 0
    for seed in DRAW_SEEDS:
        plain = _content_draws(seed, leg, monkeypatch, False)
        padded = _content_draws(seed, leg, monkeypatch, True)
        for before, after in zip(plain, padded, strict=True):
            shared = min(len(before), len(after))
            assert before[:shared] == after[:shared]
            compared += shared
    assert compared >= len(DRAW_SEEDS)


def test_deleting_an_item_the_provider_never_created_is_reported(monkeypatch):
    withdraw = ControlPlaneMixin._cp_withdraw_directives

    async def withdraw_twice(handler, ws):
        open_directives = list(handler._cp_open_directives or [])
        await withdraw(handler, ws)
        for sent_on, item_id in open_directives:
            if sent_on is ws:
                await ws.send(orjson.dumps(withdraw_directive(item_id)).decode())

    monkeypatch.setattr(ControlPlaneMixin, "_cp_withdraw_directives", withdraw_twice)

    kinds = {
        violation.kind for seed in range(DRAW_SEEDS.stop) for violation in simulate(seed, "telephony", False).violations
    }

    assert "unknown_item_deleted" in kinds


def test_a_handler_that_raises_its_own_cancellation_is_reported_as_a_crash(monkeypatch):
    async def cancels_itself(handler):
        raise asyncio.CancelledError

    monkeypatch.setattr(CallWebSocketHandler, "handle_call", cancels_itself)

    outcome = simulate(0, "telephony", False)

    assert "crash" in {violation.kind for violation in outcome.violations}


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("cancel_on_audio", [False, True])
def test_a_seed_replays_the_same_call(leg, cancel_on_audio):
    first, second = simulate(7, leg, cancel_on_audio), simulate(7, leg, cancel_on_audio)

    assert first.scenario.shape.cancel_on_uncommitted_audio is cancel_on_audio
    assert orjson.dumps(first.tape) == orjson.dumps(second.tape)
    assert first.violations == second.violations
    assert first.virtual_seconds == second.virtual_seconds > 0


def test_a_call_that_can_never_progress_is_reported_as_a_stall():
    loop = SimulatedLoop()
    try:
        with pytest.raises(SimulationStalled):
            loop.run_until_complete(loop.create_future())
    finally:
        loop.close()


def test_simulated_time_jumps_instead_of_sleeping():
    loop = SimulatedLoop()
    try:
        loop.run_until_complete(asyncio.sleep(3600))
        assert loop.time() == 3600
    finally:
        loop.close()


@pytest.mark.parametrize(("leg", "seed"), NATIVE_TRAJECTORIES)
def test_native_cascade_preserves_the_seven_retained_caller_trajectories(leg, seed):
    outcome = simulate_engine(seed, leg, VoiceEngineEnum.CASCADE, False)

    assert outcome.violations == []
    assert outcome.engine is VoiceEngineEnum.CASCADE
    generations = [entry for entry in outcome.native if entry["kind"] == "generation"]
    assert generations
    assert all(entry["request"]["tool_choice"] == "required" for entry in generations)
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    assert sum(item["complete"] and item["origin"]["caller_turn"] > 0 for item in result["playback"]) >= len(
        outcome.scenario.turns
    )
    assert any(entry["kind"] == "recognition" and entry["frames"] and entry["text"] for entry in outcome.native)
    completed = [
        entry["event"]["response"]
        for entry in outcome.native
        if entry["kind"] == "event" and entry["event"]["type"] == "response.done"
    ]
    assert any(reply["status"] == "cancelled" for reply in completed)


@pytest.mark.parametrize("leg", LEGS)
def test_native_simulation_does_not_invent_words_across_dropped_recognizer_intake(leg, monkeypatch):
    async def discard(self, pcm):
        return None

    monkeypatch.setattr(NativeRecognition, "send", discard)

    outcome = simulate_engine(8447, leg, VoiceEngineEnum.CASCADE, False)

    assert "native_recognition_lost" in {violation.kind for violation in outcome.violations}
    assert "pre_admission_speech_loss" not in {violation.kind for violation in outcome.violations}
    assert all(not entry["text"] for entry in outcome.native if entry["kind"] == "recognition")
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    assert not any(row["speaker"] == "caller" for row in result["history"])


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("frames", [0, 5])
def test_native_simulation_rejects_generated_text_without_complete_synthesis(leg, frames, monkeypatch):
    synthesize = NativeWorld.stream_speech

    async def fails(self, *args):
        received = 0
        async for pcm in synthesize(self, *args):
            if received == frames:
                raise SimulatedOutage("synthesis failed")
            received += 1
            yield pcm

    monkeypatch.setattr(NativeWorld, "stream_speech", fails)

    outcome = simulate_engine(5189, leg, VoiceEngineEnum.CASCADE, False)

    assert "native_answer_unheard" in {violation.kind for violation in outcome.violations}
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    assert not any(item["complete"] for item in result["playback"])
    assert (
        outcome.commands["response.create"]
        <= 2 * (outcome.commands["input_audio_buffer.commit"] + 1) + sum(outcome.compensations.values()) + 2
    )


@pytest.mark.parametrize("leg", LEGS)
def test_native_simulation_replays_identical_origin_and_canonical_context(leg):
    first = simulate_engine(8447, leg, VoiceEngineEnum.CASCADE, False)
    second = simulate_engine(8447, leg, VoiceEngineEnum.CASCADE, False)

    assert first.violations == second.violations == []
    assert first.scenario == make_scenario(8447, leg)
    assert orjson.dumps(first.tape) == orjson.dumps(second.tape)
    assert orjson.dumps(first.native) == orjson.dumps(second.native)


@pytest.mark.parametrize(("leg", "seed"), [("telephony", 31), ("web", 37)])
def test_native_measurement_retains_codec_and_true_interruption_boundaries(leg, seed):
    outcome = simulate_engine(seed, leg, VoiceEngineEnum.CASCADE, False)

    assert outcome.violations == []
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    partial = [item for item in result["playback"] if not item["complete"]]
    assert partial
    assert all(item["text"] == item["expected_heard_text"] for item in partial)
    assert all(item["interrupted"] for item in partial)
    if leg == "web":
        assert any(item["played_seconds"] >= 0.3 and item["text"] == "" for item in partial)


def test_native_measurement_keeps_short_barge_preadmission_loss_hard():
    outcome = simulate_engine(28, "web", VoiceEngineEnum.CASCADE, False)

    assert {violation.kind for violation in outcome.violations} == {"pre_admission_speech_loss"}
    intake = next(entry for entry in outcome.native if entry["kind"] == "intake")
    assert intake["pre_admission_words"] == {"а": 1}
    assert all(frame not in intake["admitted_frames"] for frame in (57, 58, 59))


@pytest.mark.parametrize("rate", [PROVIDER_RATE, CARRIER_RATE])
@pytest.mark.parametrize("milliseconds", [400, 600, 1000])
def test_native_codec_recognition_never_completes_a_partial_code_run(rate, milliseconds):
    loop = SimulatedLoop()
    try:
        world = NativeWorld(make_scenario(31, "telephony"), loop)
        first = world.speech_code(SpeechWord("Первое", 0, 500))
        second = world.speech_code(SpeechWord("второе", 500, 1000))
        pcm = struct.pack("<h", first) * 12000 + struct.pack("<h", second) * 12000
        if rate == CARRIER_RATE:
            resampler = PcmResampler(PROVIDER_RATE, CARRIER_RATE)
            pcm = ulaw2lin(
                lin2ulaw(b"".join(resampler.push(pcm[index : index + 960]) for index in range(0, len(pcm), 960)))
            )
        prefix = pcm[: milliseconds * rate * 2 // 1000]

        words = world.recognized_words(prefix, rate)

        assert words == tuple(
            word
            for word in (SpeechWord("Первое", 0, 500), SpeechWord("второе", 500, 1000))
            if word.end_ms <= milliseconds
        )
        assert world.recognized_words(bytes(len(prefix)), rate) == ()
    finally:
        loop.close()


def _native_terminal_playback(leg, drained, server_close):
    loop = SimulatedLoop()
    try:
        world = NativeWorld(make_scenario(37, leg), loop)
        world.item_responses["item_terminal"] = "resp_terminal"
        world.native_lengths["item_terminal"] = 1.0
        world.response_origins["resp_terminal"] = ResponseOrigin(
            0,
            1,
            NO_TOOLS,
            ResponsePurposeEnum.ANSWER,
            completion_status=CompletionStatusEnum.COMPLETED,
        )

        async def play_and_close():
            await asyncio.sleep(FRAME_SECONDS)
            if leg == "web":
                world.client.play(base64.b64encode(bytes(PROVIDER_RATE * 2)).decode(), "item_terminal", None)
            else:
                world.client.play(1.0, "item_terminal", None)
            await asyncio.sleep(1.1 if drained else 0.1)
            if server_close:
                if leg == "web":
                    world.client.disconnect()
                else:
                    await world.client.close()
            else:
                world.client.hang_up()
            await asyncio.sleep(5)

        with world.patches():
            loop.run_until_complete(play_and_close())
        return world.played("item_terminal"), world.is_answer("item_terminal")
    finally:
        loop.close()


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("drained", [False, True])
@pytest.mark.parametrize("server_close", [False, True])
def test_native_terminal_lifecycle_never_credits_queued_unheard_audio(leg, drained, server_close):
    played, complete = _native_terminal_playback(leg, drained, server_close)

    assert played == pytest.approx(1.0 if drained else 0.1)
    assert complete is drained


def test_native_terminal_keeper_detects_an_untrimmed_disconnect_ledger(monkeypatch):
    monkeypatch.setattr(NativeWorld, "stop_playout", Mock())

    played, complete = _native_terminal_playback("web", False, True)

    assert played == pytest.approx(1.0)
    assert complete is True


def test_native_current_question_keeper_detects_progress_from_the_opening(monkeypatch):
    monkeypatch.setattr(NativeWorld, "heard_since", World.heard_since)

    outcome = simulate_engine(31, "telephony", VoiceEngineEnum.CASCADE, False)

    assert "native_answer_unheard" in {violation.kind for violation in outcome.violations}


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("answer_turn", [16, 17])
def test_native_final_scorer_requires_the_observed_question_origin(leg, answer_turn):
    loop = SimulatedLoop()
    try:
        scenario = make_scenario(37, leg)
        world = NativeWorld(replace(scenario, turns=scenario.turns[:1]), loop)
        world.handler = web_handler(world) if leg == "web" else telephony_handler(world)
        world.handler._cp_caller_turns = 17
        world.turn_starts = [0.5]
        world.turn_ends = [1.0]
        world.item_responses["item_answer"] = "resp_answer"
        world.native_lengths["item_answer"] = 0.5
        world.response_origins["resp_answer"] = ResponseOrigin(
            0,
            answer_turn,
            NO_TOOLS,
            ResponsePurposeEnum.ANSWER,
            completion_status=CompletionStatusEnum.COMPLETED,
        )

        async def play_and_score():
            await asyncio.sleep(1.5)
            if leg == "web":
                world.client.play(base64.b64encode(bytes(PROVIDER_RATE)).decode(), "item_answer", None)
            else:
                world.client.play(0.5, "item_answer", None)
            await asyncio.sleep(1.0)
            assert world.heard_since(1.0) is (answer_turn == 17)
            world.handler._cp_caller_turns = 23
            check_native(world)

        loop.run_until_complete(play_and_score())

        assert {violation.kind for violation in world.violations} == (
            set() if answer_turn == 17 else {"native_answer_unheard"}
        )
        world.native_question_turns.clear()
        assert world.question_answered(1.0, world.now) is False
    finally:
        loop.close()


@pytest.mark.parametrize("leg", LEGS)
def test_native_interruption_keeper_detects_lost_complete_pcm_words(leg, monkeypatch):
    async def empty(self, pcm, rate):
        yield ()

    monkeypatch.setattr(NativeWorld, "recognize_clip", empty)

    outcome = simulate_engine(31 if leg == "telephony" else 37, leg, VoiceEngineEnum.CASCADE, False)

    assert "native_interrupted_history_lost" in {violation.kind for violation in outcome.violations}
