import asyncio
import base64
import struct
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import orjson
import pytest

from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, CallerTurnState
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.pcm_audio import PcmResampler, lin2ulaw, ulaw2lin
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.infrastructure.speechkit import SpeechWord
from src.infrastructure.transcription import ClipTranscriptionUsage
from tests.handlers import _simulation as simulation_module
from tests.handlers._simulation import (
    CALLER_SEGMENT_FLOOR_SECONDS,
    CARRIER_RATE,
    FRAME_SECONDS,
    LEGS,
    PROVIDER_RATE,
    NativeRecognition,
    NativeWorld,
    SimulatedLoop,
    SimulatedOutage,
    SimulationStalled,
    World,
    check_native,
    make_scenario,
    simulate,
    telephony_handler,
    web_handler,
)

SEEDS_PER_BLOCK = 50
BLOCKS = 4
NATIVE_TRAJECTORIES = [
    ("telephony", 3314),
    ("web", 5189),
    ("telephony", 5189),
    ("web", 6476),
    ("telephony", 6476),
    ("web", 8447),
    ("telephony", 8447),
]
RETAINED_CALLER_SEEDS = [
    ("telephony", 2926),
    ("telephony", 4020),
    ("web", 3608),
    ("web", 4206),
    ("telephony", 10216),
    ("telephony", 1052),
    ("web", 10216),
    ("telephony", 28120),
    ("web", 8671),
    ("web", 41),
    ("telephony", 41),
    ("web", 10),
    ("telephony", 10),
    ("web", 34),
    ("web", 320),
    ("web", 925),
    ("telephony", 34),
    ("telephony", 925),
    ("telephony", 949),
    ("telephony", 320),
    ("telephony", 780),
    ("telephony", 9983),
    ("telephony", 2873),
    ("telephony", 4605),
    ("telephony", 8748),
    ("telephony", 9834),
]
REISSUE_SEEDS = [("telephony", 1601), ("telephony", 4849), ("telephony", 12673), ("web", 55723)]
CONTINUED_SPEECH_SEEDS = [("telephony", 4798), ("web", 64), ("telephony", 64)]
DRAW_SEEDS = range(8)


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("block", range(BLOCKS))
def test_seeded_calls_keep_every_invariant(leg, block):
    seeds = range(block * SEEDS_PER_BLOCK, (block + 1) * SEEDS_PER_BLOCK)
    broken = {seed: result.violations for seed in seeds if (result := simulate(seed, leg)).violations}
    assert broken == {}


@pytest.mark.parametrize(("leg", "seed"), RETAINED_CALLER_SEEDS)
def test_retained_caller_trajectories_keep_every_native_invariant(leg, seed):
    assert simulate(seed, leg).violations == []


@pytest.mark.parametrize(("leg", "seed"), REISSUE_SEEDS)
def test_a_reissue_seed_keeps_every_invariant(leg, seed):
    assert simulate(seed, leg).violations == []


@pytest.mark.parametrize("seed", [353, 644, 20387, 21778, 21873, 21896, 22063, 22695, 24026, 24683])
def test_delayed_and_overlapping_caller_words_reach_history(seed):
    assert simulate(seed, "telephony").violations == []


@pytest.mark.parametrize(("leg", "seed"), CONTINUED_SPEECH_SEEDS)
def test_continued_carrier_speech_keeps_the_callers_next_words(leg, seed):
    assert simulate(seed, leg).violations == []


def test_a_fresh_simulated_provider_hears_replayed_words_independently():
    loop = SimulatedLoop()
    try:
        world = NativeWorld(make_scenario(4798, "telephony"), loop)
        world.frame_starts = [index * FRAME_SECONDS for index in range(50)]
        world.spoken = [(0.0, 0.5, "девять"), (0.5, 1.0, "десять")]
        first, fresh = NativeRecognition(world), NativeRecognition(world)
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


def _content_draws(seed, leg, monkeypatch, extra_command):
    lengths = []
    reply_ms = World.reply_ms

    def recorded_length(world):
        lengths.append(reply_ms(world))
        return lengths[-1]

    with monkeypatch.context() as patched:
        patched.setattr(World, "reply_ms", recorded_length)
        if extra_command:
            send = CascadeProvider.send

            async def padded(provider, session, command):
                if session.configuration:
                    await send(provider, session, {"type": "session.update", "session": session.configuration})
                await send(provider, session, command)

            patched.setattr(CascadeProvider, "send", padded)
        simulate(seed, leg)
    return lengths


@pytest.mark.parametrize("leg", LEGS)
def test_an_added_provider_message_leaves_reply_lengths_where_they_were(leg, monkeypatch):
    compared = 0
    for seed in DRAW_SEEDS:
        plain = _content_draws(seed, leg, monkeypatch, False)
        padded = _content_draws(seed, leg, monkeypatch, True)
        assert plain == padded
        compared += len(plain)
    assert compared >= len(DRAW_SEEDS)


def test_a_handler_that_raises_its_own_cancellation_is_reported_as_a_crash(monkeypatch):
    async def cancels_itself(handler):
        raise asyncio.CancelledError

    monkeypatch.setattr(CallWebSocketHandler, "handle_call", cancels_itself)
    assert "crash" in {violation.kind for violation in simulate(0, "telephony").violations}


@pytest.mark.parametrize("leg", LEGS)
def test_a_seed_replays_the_same_call(leg, monkeypatch):
    external_time = Mock(return_value=simulation_module.SIMULATED_EPOCH)
    monkeypatch.setattr(simulation_module.cascade, "current_business_time", external_time)
    first = simulate(7, leg)
    external_time.return_value += timedelta(days=1)
    second = simulate(7, leg)
    assert orjson.dumps(first.tape) == orjson.dumps(second.tape)
    assert orjson.dumps(first.native) == orjson.dumps(second.native)
    assert first.violations == second.violations
    assert first.virtual_seconds == second.virtual_seconds > 0


def test_simulated_word_stimuli_cover_the_sampled_onset_window():
    for seed in range(10000):
        scenario = make_scenario(seed, "web")
        assert all(segment >= CALLER_SEGMENT_FLOOR_SECONDS for turn in scenario.turns for segment in turn.segments)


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
    outcome = simulate(seed, leg)

    assert outcome.violations == []
    generations = [entry for entry in outcome.native if entry["kind"] == "generation"]
    assert generations
    for entry in generations:
        request = entry["request"]
        assert request["stream"] is True
        assert request["tools"][0]["function"]["name"] == "conversation_turn"
        assert request["tool_choice"] == "required" and not request["parallel_tool_calls"]
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    assert sum(item["complete"] and item["origin"]["caller_turn"] > 0 for item in result["playback"]) >= len(
        outcome.scenario.turns
    )
    assert any(entry["kind"] == "recognition" and entry["frames"] and entry["text"] for entry in outcome.native)


@pytest.mark.parametrize("leg", LEGS)
def test_native_simulation_does_not_invent_words_across_dropped_recognizer_intake(leg, monkeypatch):
    async def discard(self, pcm):
        return None

    monkeypatch.setattr(NativeRecognition, "send", discard)

    outcome = simulate(8447, leg)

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

    outcome = simulate(5189, leg)

    assert "native_answer_unheard" in {violation.kind for violation in outcome.violations}
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    assert not any(item["complete"] for item in result["playback"])
    assert (
        outcome.commands["response.create"]
        <= 2 * (outcome.commands["input_audio_buffer.commit"] + 1) + sum(outcome.compensations.values()) + 2
    )


@pytest.mark.parametrize("leg", LEGS)
def test_native_simulation_replays_identical_origin_and_canonical_context(leg, monkeypatch):
    first = simulate(8447, leg)
    second = simulate(8447, leg)

    assert first.violations == second.violations == []
    assert first.scenario == make_scenario(8447, leg)
    assert orjson.dumps(first.tape) == orjson.dumps(second.tape)
    assert orjson.dumps(first.native) == orjson.dumps(second.native)
    assert first.scenario.greeting
    result = next(entry for entry in first.native if entry["kind"] == "result")
    assert result["history"][0]["text"] == simulation_module.GREETING

    generate = NativeWorld.generate
    damaged = set()

    async def missing_turn(self, **request):
        for message in reversed(request["messages"]):
            if message["role"] != "user":
                continue
            try:
                annotated = orjson.loads(message["content"])
            except orjson.JSONDecodeError:
                continue
            if isinstance(annotated, dict) and annotated.get("speaker") == "caller":
                del annotated["turn"]
                message["content"] = orjson.dumps(annotated).decode()
                damaged.add(self.handler.provider_ws.reply.identity)
                break
        return await generate(self, **request)

    monkeypatch.setattr(NativeWorld, "generate", missing_turn)
    broken = simulate(8447, leg)
    assert damaged
    assert "native_answer_unheard" in {violation.kind for violation in broken.violations}
    result = next(entry for entry in broken.native if entry["kind"] == "result")
    assert not any(item["complete"] and item["response_id"] in damaged for item in result["playback"])


@pytest.mark.parametrize(("leg", "seed"), [("telephony", 31), ("web", 37), ("web", 6446)])
def test_native_measurement_retains_codec_and_true_interruption_boundaries(leg, seed):
    outcome = simulate(seed, leg)

    assert outcome.violations == []
    result = next(entry for entry in outcome.native if entry["kind"] == "result")
    partial = [item for item in result["playback"] if not item["complete"]]
    if seed == 6446:
        greeting = result["playback"][0]
        assert greeting["complete"]
        assert greeting["receiver_cutoff_ms"] == 1140
        assert greeting["text"] == greeting["expected_heard_text"] == "Здравствуйте! Чем могу помочь?"
        assert not greeting["interrupted"]
        assert partial == []
        return
    assert partial
    assert all(item["text"] == item["expected_heard_text"] for item in partial)
    assert all(item["interrupted"] for item in partial)
    if leg == "web":
        assert any(item["played_seconds"] >= 0.3 and item["text"] == "" for item in partial)


@pytest.mark.parametrize("leg", LEGS)
def test_native_completion_frontier_keeps_partial_and_failed_delivery_hard(leg, subtests):
    loop = SimulatedLoop()
    try:
        world = NativeWorld(make_scenario(6446, leg), loop)
        world.handler = web_handler(world) if leg == "web" else telephony_handler(world)
        item, response = "item_frontier", "resp_frontier"
        world.item_responses[item] = response
        world.native_lengths[item] = 1.14
        world.native_playout = [(0.0, 1.1398815114736005, item)]
        origin = ResponseOrigin(0, 0, NO_TOOLS, ResponsePurposeEnum.ANSWER)
        world.response_origins[response] = origin
        loop.run_until_complete(asyncio.sleep(2))
        for status in (CompletionStatusEnum.COMPLETED, CompletionStatusEnum.CANCELLED, CompletionStatusEnum.UNKNOWN):
            origin.completion_status = status
            for observed_ms in (None, 1139, 1140, 1141):
                with subtests.test(status=status, observed_ms=observed_ms):
                    world.handler.tape.entries.clear()
                    if observed_ms is not None:
                        world.handler.tape.note_played(world.now, 0, item, observed_ms, True)
                    assert world.is_answer(item) is (
                        leg == "web" and observed_ms == 1140 and status is CompletionStatusEnum.COMPLETED
                    )
        origin.completion_status = CompletionStatusEnum.COMPLETED
        world.handler.tape.entries.clear()
        world.handler.tape.note_played(world.now, 0, item, 1139, True)
        world.handler.tape.note_played(world.now, 0, item, 1140, True)
        assert not world.is_answer(item)
    finally:
        loop.close()


def test_native_measurement_keeps_short_barge_preadmission_loss_hard(monkeypatch):
    outcome = simulate(28, "web")

    assert outcome.violations == []
    intake = next(entry for entry in outcome.native if entry["kind"] == "intake")
    assert intake["pre_admission_words"] == {}
    assert all(frame in intake["admitted_frames"] for frame in (57, 58, 59))
    voice_ended = CallerTurnEngine.voice_ended

    def discard_short_speech(engine):
        if engine.state is CallerTurnState.SELF_SPEAKING:
            engine._clear_barge()
            engine._held.clear()
            return []
        return voice_ended(engine)

    monkeypatch.setattr(CallerTurnEngine, "voice_ended", discard_short_speech)
    broken = simulate(28, "web")
    assert {violation.kind for violation in broken.violations} == {"pre_admission_speech_loss"}


@pytest.mark.parametrize(("leg", "prefix_seconds"), [("web", 0.04), ("telephony", 0.055)])
def test_native_quiet_prefix_keeper_detects_lost_preonset_speech(leg, prefix_seconds, monkeypatch):
    scenario = make_scenario(64, leg)
    turn = replace(scenario.turns[0], segments=(prefix_seconds, *scenario.turns[0].segments[1:]))
    monkeypatch.setattr(simulation_module, "make_scenario", lambda seed, selected_leg: replace(scenario, turns=(turn,)))
    healthy = simulate(64, leg)
    assert healthy.violations == []
    intake = next(entry for entry in healthy.native if entry["kind"] == "intake")
    assert intake["forwarded_words"]["а"] == 1
    assert intake["recognized_words"]["а"] == 1
    release = CallerTurnEngine._release_held_continuation
    finish = CallerTurnEngine._own_speech_finished

    def discard_quiet_prefix(engine):
        return [] if engine.state is CallerTurnState.LISTENING else release(engine)

    def discard_playback_tail(engine):
        intents = finish(engine)
        if engine.state is CallerTurnState.LISTENING:
            engine._held.clear()
        return intents

    monkeypatch.setattr(CallerTurnEngine, "_release_held_continuation", discard_quiet_prefix)
    monkeypatch.setattr(CallerTurnEngine, "_own_speech_finished", discard_playback_tail)
    broken = simulate(64, leg)
    assert "pre_admission_speech_loss" in {violation.kind for violation in broken.violations}
    lost = next(entry for entry in broken.native if entry["kind"] == "intake")
    assert lost["pre_admission_words"] == {"а": 1}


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

    outcome = simulate(31, "telephony")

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


def _interrupted_history_score(leg, receiver_ms, recovery_ms, text):
    loop = SimulatedLoop()
    try:
        world = NativeWorld(replace(make_scenario(31, leg), turns=()), loop)
        world.handler = web_handler(world) if leg == "web" else telephony_handler(world)
        item, response = "item_cutoff_control", "resp_cutoff_control"
        rate = PROVIDER_RATE if leg == "web" else CARRIER_RATE
        words = (SpeechWord("Первое", 0, 400), SpeechWord("второе", 400, 800), SpeechWord("третье", 800, 1200))
        codes = tuple(world.speech_code(word) for word in words)
        pcm = b"".join(
            struct.pack("<h", simulation_module.native_code(code, rate)) * (rate * 400 // 1000) for code in codes
        )
        world.native_word_items[item] = codes
        world.native_lengths[item] = 1.2
        world.item_responses[item] = response
        world.response_origins[response] = ResponseOrigin(
            0,
            0,
            NO_TOOLS,
            ResponsePurposeEnum.ANSWER,
            completion_status=CompletionStatusEnum.CANCELLED,
            history=replace(MessageBuilder.assistant_message(text), interrupted=True),
        )

        async def play_and_score():
            await asyncio.sleep(FRAME_SECONDS)
            if leg == "web":
                world.client.play(base64.b64encode(pcm).decode(), item, None)
            else:
                world.client.play(1.2, item, None)
            await asyncio.sleep(receiver_ms / 1000)
            world.stop_playout()
            usage = ClipTranscriptionUsage()
            async for _ in world.record_recovery(pcm[: recovery_ms * rate * 2 // 1000], rate, usage):
                pass
            check_native(world)

        loop.run_until_complete(play_and_score())
        result = next(entry for entry in world.native if entry["kind"] == "result")
        return world.violations, result["playback"][0]
    finally:
        loop.close()


@pytest.mark.parametrize("leg", LEGS)
def test_native_interruption_keeper_detects_lost_complete_pcm_words(leg, monkeypatch, subtests):
    for receiver_ms, recovery_ms, text, valid in (
        (750, 850, "Первое второе", leg == "telephony"),
        (850, 750, "Первое", leg == "telephony"),
        (850, 850, "Первое второе", True),
        (1050, 1100, "Первое", False),
        (1050, 1100, "Первое второе третье", False),
        (1050, 1100, "второе Первое", False),
        (750, 850, "Первое", leg == "web"),
        (1050, 1100, "", False),
    ):
        with subtests.test(receiver_ms=receiver_ms, recovery_ms=recovery_ms, text=text):
            violations, playback = _interrupted_history_score(leg, receiver_ms, recovery_ms, text)
            assert {violation.kind for violation in violations} == (
                set() if valid else {"native_interrupted_history_lost"}
            )
            assert playback["receiver_cutoff_ms"] == receiver_ms
            assert playback["recovery_cutoff_ms"] == recovery_ms
            assert playback["uncertain_word_ends_ms"] == (
                [800] if leg == "telephony" and receiver_ms != recovery_ms and receiver_ms < 1000 else []
            )

    complete = []

    async def empty(self, pcm, rate, usage):
        words = self.recognized_words(pcm, rate)
        if words:
            assert len(pcm) >= words[-1].end_ms * rate * 2 // 1000
            complete.append(words)
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield ()
        usage.completed = bool(pcm)

    monkeypatch.setattr(NativeWorld, "recognize_clip", empty)

    for seed in (31,) if leg == "telephony" else (37, 4206):
        complete.clear()
        outcome = simulate(seed, leg)
        assert complete
        recoveries = [entry for entry in outcome.native if entry["kind"] == "recovery" and entry["pcm_words"]]
        assert recoveries
        assert all(entry["item_id"] is not None for entry in recoveries)
        assert "native_interrupted_history_lost" in {violation.kind for violation in outcome.violations}
