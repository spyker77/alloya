import asyncio
import base64
import math
import struct
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler
from webrtc_noise_gain import AudioProcessor

from src.ai.eou.detector import EndOfUtterance
from src.config import CONFIG
from src.enums.assistant import OpenAIVoiceEnum, VadEngineEnum, YandexVoiceEnum
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState
from src.handlers.call_helpers.caller_vad import CallerVad, VadEvent
from src.handlers.call_helpers.constants import (
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_REASK_AFTER_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    MANUAL_SPEECH_ONSET_MS,
)
from src.handlers.call_helpers.control_plane import IDLE_REENGAGE_LINE
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.telephony.events import TelephonyMediaReceived

FRAME_MS = 10


def feed(vad, is_speech, ms):
    seen = (vad.observe(is_speech, FRAME_MS) for _ in range(ms // FRAME_MS))
    return [event for event in seen if event is not None]


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance_ms(self, ms):
        self.now += ms / 1000


@pytest.mark.parametrize("provider", [YandexRealtimeProvider(), OpenAIRealtimeProvider()], ids=["yandex", "openai"])
def test_manual_mode_sends_no_turn_detection_at_all(provider):
    assert provider.turn_detection(VadEngineEnum.MANUAL) is None


@pytest.mark.parametrize("provider", [YandexRealtimeProvider(), OpenAIRealtimeProvider()], ids=["yandex", "openai"])
def test_server_mode_is_untouched_by_the_manual_work(provider):
    config = provider.turn_detection(VadEngineEnum.SERVER_VAD)

    assert config["type"] == "server_vad"
    assert config["silence_duration_ms"] == 900


def test_openai_serves_semantic_endpointing_natively():
    config = OpenAIRealtimeProvider().turn_detection(VadEngineEnum.SEMANTIC)

    assert config["type"] == "semantic_vad"
    assert config["interrupt_response"] is True


def test_yandex_degrades_a_strategy_it_cannot_honour_instead_of_sending_it():
    config = YandexRealtimeProvider().turn_detection(VadEngineEnum.SEMANTIC)

    assert config["type"] == "server_vad"


@pytest.mark.parametrize("provider", [YandexRealtimeProvider(), OpenAIRealtimeProvider()], ids=["yandex", "openai"])
def test_every_provider_answers_every_engine_the_config_can_hold(provider):
    resolved = {engine: provider.turn_detection(engine) for engine in VadEngineEnum}

    assert [e for e, cfg in resolved.items() if cfg is None] == [VadEngineEnum.MANUAL]


def test_a_single_noisy_frame_does_not_open_a_turn():
    vad = CallerVad()

    assert feed(vad, True, FRAME_MS) == []
    assert vad.speaking is False


def test_speech_opens_a_turn_and_trailing_silence_ends_it():
    vad = CallerVad()

    opened = feed(vad, True, 500)
    early = feed(vad, False, MANUAL_ENDPOINT_SILENCE_MS - FRAME_MS)
    ended = feed(vad, False, FRAME_MS)

    assert opened == [VadEvent.SPEECH_STARTED]
    assert early == [VadEvent.SILENCE_STARTED]
    assert ended == [VadEvent.SPEECH_ENDED]


def test_a_pause_shorter_than_the_endpoint_keeps_one_turn_open():
    vad = CallerVad()

    feed(vad, True, 300)
    events = feed(vad, False, MANUAL_ENDPOINT_SILENCE_MS - FRAME_MS) + feed(vad, True, 300)

    assert VadEvent.SPEECH_ENDED not in events
    assert vad.speaking is True


def test_every_pause_long_enough_to_end_a_turn_is_speculated_on_first():
    vad = CallerVad()
    feed(vad, True, 300)

    first = feed(vad, False, MANUAL_SPECULATIVE_SILENCE_MS)
    resumed = feed(vad, True, 300)
    second = feed(vad, False, MANUAL_SPECULATIVE_SILENCE_MS)
    ended = feed(vad, False, MANUAL_ENDPOINT_SILENCE_MS - MANUAL_SPECULATIVE_SILENCE_MS)

    assert first == [VadEvent.SILENCE_STARTED]
    assert resumed == [VadEvent.SPEECH_STARTED]
    assert second == [VadEvent.SILENCE_STARTED]
    assert ended == [VadEvent.SPEECH_ENDED]


def test_a_single_noisy_resume_frame_does_not_invalidate_the_speculative_pause():
    vad = CallerVad()
    feed(vad, True, 300)
    assert feed(vad, False, MANUAL_SPECULATIVE_SILENCE_MS) == [VadEvent.SILENCE_STARTED]

    noisy = feed(vad, True, FRAME_MS)
    confirmed = feed(vad, True, MANUAL_SPEECH_ONSET_MS - FRAME_MS)

    assert noisy == []
    assert confirmed == [VadEvent.SPEECH_STARTED]


def test_the_apm_speech_flag_we_already_compute_drives_the_endpoint():
    def speech_pcm(ms, rate=16000):
        out = bytearray()
        for i in range(int(rate * ms / 1000)):
            t = i / rate
            env = 0.5 * (1 + math.sin(2 * math.pi * 5 * t))
            sample = 6000 * env * (math.sin(2 * math.pi * 120 * t) + 0.6 * math.sin(2 * math.pi * 700 * t)) / 2
            out += struct.pack("<h", max(-32768, min(32767, int(sample))))
        return bytes(out)

    apm = AudioProcessor(0, 2)
    vad = CallerVad(endpoint_silence_ms=80)
    speech = speech_pcm(800)
    frames = [speech[i : i + 320] for i in range(0, len(speech) - 319, 320)]
    frames += [b"\x00" * 320] * 30

    events = [vad.observe(apm.Process10ms(f).is_speech, FRAME_MS) for f in frames]
    seen = [e for e in events if e is not None]
    ended_at_frame = events.index(VadEvent.SPEECH_ENDED)

    overshoot = (ended_at_frame + 1) * FRAME_MS - 800
    assert [e for e in seen if e is not VadEvent.SILENCE_STARTED] == [
        VadEvent.SPEECH_STARTED,
        VadEvent.SPEECH_ENDED,
    ]
    assert 0 <= overshoot <= 120  # two-sided: firing EARLY is the cut-off-the-caller failure


@pytest.mark.parametrize("voice", list(YandexVoiceEnum))
def test_every_configured_voice_survives_a_provider_switch(voice):
    resolved = OpenAIRealtimeProvider().voice(voice.value)

    assert resolved in set(OpenAIVoiceEnum)


def test_the_home_provider_leaves_its_own_voices_alone():
    assert YandexRealtimeProvider().voice(YandexVoiceEnum.MARINA.value) == "marina"
    assert OpenAIRealtimeProvider().voice(OpenAIVoiceEnum.ALLOY.value) == "alloy"


def _pcm8k(ms: int) -> bytes:
    return b"\x01\x00" * int(8000 * ms / 1000)


def _voiced8k(ms: int) -> bytes:
    samples = int(8000 * ms / 1000)
    return b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * n / 8000))) for n in range(samples))


def _web_speech_pcm24(ms: int) -> bytes:
    out = bytearray()
    for i in range(int(24000 * ms / 1000)):
        t = i / 24000
        env = 0.5 * (1 + math.sin(2 * math.pi * 5 * t))
        sample = 6000 * env * (math.sin(2 * math.pi * 120 * t) + 0.6 * math.sin(2 * math.pi * 700 * t)) / 2
        out += struct.pack("<h", max(-32768, min(32767, int(sample))))
    return bytes(out)


async def settle(handler):
    for task in list(handler._caller_score_tasks or ()):
        await task


def decides(monkeypatch, complete: bool, probability: float = 0.9) -> list[float]:
    thresholds: list[float] = []

    def scored(frames, rate, threshold):
        thresholds.append(threshold)
        return EndOfUtterance(complete=complete, probability=probability, inferred=True)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", scored)
    return thresholds


def manual_handler(monkeypatch, complete: bool = True, make=make_call_handler):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    decides(monkeypatch, complete)
    handler = make()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    return handler


def sent(handler) -> list[str]:
    return [orjson.loads(c.args[0])["type"] for c in handler.provider_ws.send.call_args_list]


async def speak_and_stop(handler, ms: int = 20):
    payload = base64.b64encode(lin2ulaw(_pcm8k(ms))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)


async def test_the_bridge_voice_event_drives_the_turn_only_under_manual_turns(monkeypatch):
    handler = make_call_handler()

    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.SERVER_VAD)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    assert handler.turn.caller_speaking is False

    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    assert handler.turn.caller_speaking is True


async def test_a_finished_utterance_commits_and_asks_in_one_breath(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)

    await speak_and_stop(handler)

    assert sent(handler) == ["input_audio_buffer.append", "input_audio_buffer.commit", "response.create"]


async def test_an_unfinished_utterance_is_left_open_instead_of_cut_off(monkeypatch):
    handler = manual_handler(monkeypatch, complete=False)

    await speak_and_stop(handler)

    assert "input_audio_buffer.commit" not in sent(handler)


async def test_a_committed_turn_records_the_latency_mark_the_dashboards_read(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)

    await speak_and_stop(handler)

    assert handler.state.turn_latency.vad_window_ms == MANUAL_ENDPOINT_SILENCE_MS
    assert handler.state.turn_latency.mark_first_audio_delta(handler.clock.now()) is not None


async def test_caller_audio_is_withheld_while_a_reply_we_want_is_in_flight(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)
    handler.provider_ws.send.reset_mock()

    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=2, track="inbound"))

    assert sent(handler) == []


async def test_the_withheld_audio_is_delivered_when_the_reply_lands(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)
    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=2, track="inbound"))
    handler.provider_ws.send.reset_mock()

    await handler._cp_caller_turns_reply_finished()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=3, track="inbound"))

    assert sent(handler) == ["input_audio_buffer.append", "input_audio_buffer.append"]


async def test_a_stalled_turn_is_reasked_once(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now
    await speak_and_stop(handler)
    handler.provider_ws.send.reset_mock()

    handler.clock.advance(MANUAL_REASK_AFTER_MS / 1000)
    await handler._cp_run_caller_intents(handler.caller_turn.tick())
    await handler._cp_run_caller_intents(handler.caller_turn.tick())

    assert sent(handler) == ["response.create"]


async def test_a_turn_that_answered_is_never_reasked(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now
    await speak_and_stop(handler)
    await handler._cp_caller_turns_reply_started()
    handler.provider_ws.send.reset_mock()

    handler.clock.advance(MANUAL_REASK_AFTER_MS / 1000 * 3)
    await handler._cp_run_caller_intents(handler.caller_turn.tick())

    assert sent(handler) == []


async def test_playing_an_injected_clip_puts_the_caller_engine_into_self_speaking(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    seen = []
    monkeypatch.setattr(
        type(handler), "_cp_send_audio_chunk", AsyncMock(side_effect=lambda *a: seen.append(handler.caller_turn.state))
    )

    await handler._cp_play_pcm(_pcm8k(40), 8000, "вы на связи?")

    assert seen and all(state is CallerTurnState.SELF_SPEAKING for state in seen)
    assert handler.caller_turn.state is CallerTurnState.LISTENING


async def test_our_own_nudge_echo_never_commits_a_caller_turn(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await handler._cp_caller_turns_self_speech(True)

    await speak_and_stop(handler, ms=MANUAL_BARGE_IN_MIN_VOICE_MS - 20)

    assert "input_audio_buffer.commit" not in sent(handler)
    assert handler.caller_turn.state is CallerTurnState.SELF_SPEAKING


async def test_a_caller_talking_over_our_clip_stops_it_and_flushes_the_carrier(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    chunks: list[bytes] = []
    monkeypatch.setattr(
        type(handler),
        "_cp_send_audio_chunk",
        AsyncMock(side_effect=lambda pcm, rate: chunks.append(pcm)),
    )
    clip = asyncio.create_task(handler._cp_play_pcm(_pcm8k(2000), 8000, "Секунду, уточняю."))
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()

    for _ in range(40):
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await asyncio.sleep(0)
        if clip.done():
            break

    assert await clip is False
    assert len(chunks) < 100
    handler.telephony.send_clear.assert_awaited()
    assert handler.caller_turn.state is CallerTurnState.SPEAKING
    assert "input_audio_buffer.append" in sent(handler)


async def test_a_backchannel_during_our_clip_lets_it_finish(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    chunks: list[bytes] = []
    monkeypatch.setattr(
        type(handler),
        "_cp_send_audio_chunk",
        AsyncMock(side_effect=lambda pcm, rate: chunks.append(pcm)),
    )
    clip = asyncio.create_task(handler._cp_play_pcm(_pcm8k(1000), 8000, "Секунду, уточняю."))
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    for _ in range(5):
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    assert await clip is True
    assert len(chunks) == 50
    handler.telephony.send_clear.assert_not_awaited()
    assert "input_audio_buffer.append" not in sent(handler)


async def test_the_web_leg_tells_the_browser_about_a_caller_who_barges_over_the_check_in(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_web_handler(clock=DrivenClock()))
    monkeypatch.setattr(type(handler), "_cp_send_audio_chunk", AsyncMock())
    clip = asyncio.create_task(handler._cp_play_pcm(_web_speech_pcm24(3000), 24000, IDLE_REENGAGE_LINE))
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)

    for _ in range(12):
        await handler._cp_caller_turns_frame(_web_speech_pcm24(20), 24000)
        await asyncio.sleep(0)
        if clip.done():
            break

    browser = [c.args[0] for c in handler.send_to_browser.await_args_list]
    assert await clip is False
    assert {"type": "stop_playback"} in browser
    assert {"type": "user_speaking", "speaking": True} in browser
    assert handler.caller_turn.state is CallerTurnState.SPEAKING


def test_the_web_leg_reports_how_its_caller_turns_were_committed(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=make_web_handler)
    handler.state.caller_turn_rungs["model:r0"] += 2
    handler.state.caller_turn_rungs["cap:rcap"] += 1
    handler.state.caller_resumed_after_commit["model:r0"] += 1

    payload = handler._call_ended_payload("user_hangup")

    assert payload["caller_turns"] == dict(handler.state.caller_turn_reasons)
    assert payload["caller_turn_rungs"] == dict(handler.state.caller_turn_rungs)
    assert payload["caller_eou_scores"] == dict(handler.state.caller_eou_score_rungs)
    assert payload["caller_resumed_after_commit"] == dict(handler.state.caller_resumed_after_commit)
    assert payload["eou_rung_thresholds"] == list(CONFIG.EOU_RUNG_THRESHOLDS)


async def test_a_media_leg_without_a_voice_source_uses_provider_endpointing_from_the_first_frame(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler._cp_push_session_update = AsyncMock()
    handler.call = SimpleNamespace(id=handler.call.id, status=None, started_at=None, workspace_id=None)

    await handler._cp_negotiate_caller_voice_source(voice_events=False)

    assert handler._cp_provider_vad_forced is True
    assert handler._cp_owns_caller_turns is False
    assert handler._cp_push_session_update.await_count == 1


async def test_a_degraded_leg_keeps_provider_vad_on_every_later_session_update(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler._cp_push_session_update = AsyncMock()
    await handler._cp_negotiate_caller_voice_source(voice_events=False)

    turn_detection = handler._cp_turn_detection()

    assert turn_detection is not None
    assert turn_detection["type"] == "server_vad"


async def test_a_media_leg_that_does_advertise_a_voice_source_keeps_manual_turns(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler._cp_push_session_update = AsyncMock()

    await handler._cp_negotiate_caller_voice_source(voice_events=True)

    assert handler._cp_provider_vad_forced is False
    assert handler._cp_owns_caller_turns is True
    assert handler._cp_push_session_update.await_count == 0


async def test_server_vad_never_gates_the_mic(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.SERVER_VAD)
    handler = make_call_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state = SimpleNamespace(name="OPEN")

    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))

    assert sent(handler) == ["input_audio_buffer.append"]


async def test_both_legs_run_manual_turns_from_the_one_shared_implementation(monkeypatch):
    telephony = manual_handler(monkeypatch, complete=True, make=make_call_handler)
    web = manual_handler(monkeypatch, complete=True, make=make_web_handler)

    assert type(telephony.caller_turn) is type(web.caller_turn)
    assert telephony._cp_run_caller_intent.__func__ is web._cp_run_caller_intent.__func__


async def test_the_web_probe_drives_the_same_commit_path_as_the_telephony_bridge(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=make_web_handler)

    speech, silence = _web_speech_pcm24(800), bytes(2 * 24000)
    for chunk in (speech, silence):
        await handler._cp_caller_turns_frame(chunk, 24000)
        for voice in handler.voice_probe.observe(chunk, 24000):
            await handler._cp_caller_vad_event(voice)
    await settle(handler)

    assert "input_audio_buffer.commit" in sent(handler)


async def test_a_score_from_a_dead_session_never_drives_the_new_sessions_turn(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    handler = make_call_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    old_session_gate, new_session_gate = threading.Event(), threading.Event()

    def gated(frames, rate, threshold):
        gate = old_session_gate if len(frames[0]) == 320 else new_session_gate
        gate.wait(2)
        return EndOfUtterance(complete=True, probability=0.9, inferred=True)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", gated)

    async def hear(handler, ms):
        payload = base64.b64encode(lin2ulaw(_pcm8k(ms))).decode()
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
        await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    await hear(handler, 20)
    orphaned = next(iter(handler._caller_score_tasks))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    handler._cp_init_caller_turns()
    await hear(handler, 40)
    handler.provider_ws.send.reset_mock()
    old_session_gate.set()
    await orphaned

    assert "input_audio_buffer.commit" not in sent(handler)

    new_session_gate.set()
    await settle(handler)


async def test_cancelling_caller_turn_tasks_reaches_every_score_in_flight(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    handler = make_call_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    release = threading.Event()

    def gated(frames, rate, threshold):
        release.wait(2)
        return EndOfUtterance(complete=True, probability=0.9, inferred=True)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", gated)

    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    first = next(iter(handler._caller_score_tasks))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    tasks = list(handler._caller_score_tasks)
    handler._cp_cancel_caller_turn_tasks()
    release.set()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert first in tasks
    assert len(tasks) == 2
    assert all(task.cancelled() for task in tasks)
    assert "input_audio_buffer.commit" not in sent(handler)


async def test_a_stalled_reply_is_reasked_even_when_no_audio_frames_arrive(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now
    await speak_and_stop(handler)
    handler.provider_ws.send.reset_mock()

    handler.clock.advance(MANUAL_REASK_AFTER_MS / 1000)
    await handler._cp_tick_caller_turns()

    assert sent(handler) == ["response.create"]


async def test_a_reconnect_mid_reply_does_not_leave_the_caller_muted(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)

    handler._cp_cancel_caller_turn_tasks()
    handler._cp_init_caller_turns()
    handler.provider_ws.send.reset_mock()
    payload = base64.b64encode(lin2ulaw(_pcm8k(20))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=9, track="inbound"))

    assert sent(handler) == ["input_audio_buffer.append"]


@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("supports", [False, True])
@pytest.mark.parametrize("eou", [False, True])
def test_the_session_and_the_turn_owner_never_disagree_about_who_endpoints(monkeypatch, forced, supports, eou):
    handler = make_call_handler()
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.eou_available", lambda: eou)
    monkeypatch.setattr(type(handler), "SUPPORTS_MANUAL_TURNS", supports)
    handler._cp_provider_vad_forced = forced

    drives_turns = handler._cp_owns_caller_turns
    session_leaves_endpointing_to_us = handler._cp_turn_detection() is None

    assert drives_turns is session_leaves_endpointing_to_us
    assert drives_turns is (supports and eou and not forced)


async def test_each_rung_of_the_ladder_is_scored_against_its_own_threshold(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    thresholds = decides(monkeypatch, complete=False)
    handler = make_call_handler()
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now

    await speak_and_stop(handler)
    for _ in range(4):
        handler.clock.advance(MANUAL_MISSED_ENDPOINT_RESCORE_MS / 1000)
        await handler._cp_run_caller_intents(handler.caller_turn.tick())
        await settle(handler)

    assert thresholds == [0.5, 0.7, 0.9]


def _payloads(handler):
    return [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def _pushing_handler(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)
    handler = make_call_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    handler.tools_executor = AsyncMock()
    handler.tools_executor.build_tools_list = AsyncMock(return_value=[])
    handler.assistant_config.amplua = "neutral"
    handler.system_message = "Чистый системный промпт"
    return handler


async def test_a_mid_call_config_push_never_rearms_what_the_session_already_has(monkeypatch):
    handler = _pushing_handler(monkeypatch)

    await handler._cp_push_active_config()
    await handler._cp_push_active_config()

    first, second = _payloads(handler)
    assert first["session"]["audio"]["input"]["turn_detection"] is None
    assert "turn_detection" not in second["session"]["audio"]["input"]
    assert second["session"]["instructions"] == "Чистый системный промпт"


async def test_a_degraded_leg_arms_provider_vad_exactly_once(monkeypatch):
    handler = _pushing_handler(monkeypatch)
    handler.state.waiting_for_initial_greeting = True

    await handler._cp_degrade_to_provider_vad()
    await handler._cp_arm_greeting_vad()

    payloads = _payloads(handler)
    armed = [p for p in payloads if "turn_detection" in p["session"]["audio"]["input"]]
    assert len(payloads) == 2
    assert len(armed) == 1
    assert armed[0]["session"]["audio"]["input"]["turn_detection"]["type"] == "server_vad"


async def test_the_greeting_scrub_reaches_manual_sessions_too(monkeypatch):
    handler = _pushing_handler(monkeypatch)
    handler.state.waiting_for_initial_greeting = True

    await handler._cp_arm_greeting_vad()

    (payload,) = _payloads(handler)
    assert payload["session"]["instructions"] == "Чистый системный промпт"


async def test_a_reconnected_session_is_armed_from_scratch(monkeypatch):
    handler = _pushing_handler(monkeypatch)

    await handler._cp_push_active_config()
    fresh = AsyncMock()
    fresh.state = SimpleNamespace(name="OPEN")
    handler.provider_ws = fresh
    await handler._cp_push_session(fresh, None, handler.system_message)

    (payload,) = _payloads(handler)
    assert payload["session"]["audio"]["input"]["turn_detection"] is None


async def test_a_failed_score_returns_the_turn_to_the_ladder_instead_of_wedging_it(monkeypatch):
    monkeypatch.setattr(CONFIG, "VAD_ENGINE", VadEngineEnum.MANUAL)

    def boom(frames, rate, threshold):
        raise ValueError("odd byte count")

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", boom)
    handler = make_call_handler()
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now

    await speak_and_stop(handler)

    assert handler.caller_turn.score_in_flight is None
    assert handler.caller_turn.state is CallerTurnState.ENDPOINTING
