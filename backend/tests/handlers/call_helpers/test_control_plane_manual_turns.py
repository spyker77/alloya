import asyncio
import base64
import math
import struct
import threading
from contextlib import asynccontextmanager
from functools import partial
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from webrtc_noise_gain import AudioProcessor

from src.ai.control import ControlOutcome
from src.ai.eou.detector import EndOfUtterance
from src.ai.prompt_assembler import NO_EXTERNAL_WRITES_RULE, build_call_facts_section
from src.config import CONFIG
from src.enums.assistant import BuiltinToolEnum, EndpointReasonEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallerIntentEnum,
    ControlAction,
    SideActionEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.caller_turn_engine import (
    CallerResumedAfterCommit,
    CallerTurnState,
    CommitCallerTurn,
    ForwardCallerAudio,
    NotifyCallerSpeaking,
    RequestReply,
    ScoreEndpoint,
)
from src.handlers.call_helpers.caller_vad import CallerVad, VadEvent
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_EXTENSION_MS,
    CALL_VAD_SILENCE_MS,
    LIMITS,
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    MANUAL_SPEECH_LOOKBACK_MS,
    MANUAL_SPEECH_ONSET_MS,
    ORPHAN_TRANSCRIPT_WINDOW_MS,
    TIMEOUTS,
)
from src.handlers.call_helpers.control_plane import NO_REGREET_WHISPER, OUTBOUND_REINTRO_WHISPER, SELF_ECHO_TAIL_SECONDS
from src.handlers.call_helpers.lines import (
    HOLD_REASSURE_LINE,
    IDLE_REENGAGE_LINE,
    OPT_OUT_ACKNOWLEDGED_LINE,
    OPT_OUT_CONFIRM_LINE,
    TOOL_FILLER_LINES,
)
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ENDPOINT_UNCERTAIN_INSTRUCTIONS, ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.telephony.events import TelephonyMediaReceived
from src.infrastructure.speechkit import SynthesizedSpeech
from src.models.do_not_call import DoNotCallNumber
from src.models.message import Message
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, record_opt_out
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler, native_response_created
from tests.handlers._native_audio import deliver_native_audio
from tests.handlers._parity import (
    COORDINATOR,
    TEAM_LEG_IDS,
    TEAM_LEGS,
    ParityLeg,
    _assert_lifecycle_history,
    _wire_reconnect,
)
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event
from tests.handlers._turn_replay import spoken_turn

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
    assert 0 <= overshoot <= 120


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
    while pending := [task for task in (handler._caller_side_tasks or ()) if not task.done()]:
        await asyncio.gather(*pending)


def decides(monkeypatch, complete: bool, probability: float = 0.9) -> list[float]:
    thresholds: list[float] = []

    def scored(frames, rate, threshold):
        thresholds.append(threshold)
        return EndOfUtterance(complete=complete, probability=probability)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", scored)
    return thresholds


def manual_handler(monkeypatch, complete: bool = True, make=make_call_handler):
    decides(monkeypatch, complete)
    handler = make()
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    handler.provider_ws.reply = None
    handler._launch_control_decision = MagicMock()
    return handler


def sent(handler) -> list[str]:
    return wire_types(handler.provider_ws)


def reply_created(response_id: str) -> dict:
    return {"type": "response.created", "response": {"id": response_id}}


async def provider_sends(handler, *events: dict) -> None:
    for event in events:
        if event["type"] == "response.created" and "origin" not in event["response"]:
            event = {
                **event,
                "response": {
                    **event["response"],
                    **native_response_created(handler, event["response"]["id"])["response"],
                },
            }
        await handler._cp_dispatch_provider_event(event)


def truncated_items(handler) -> list[tuple[str, int]]:
    frames = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    return [(f["item_id"], f["audio_end_ms"]) for f in frames if f["type"] == "conversation.item.truncate"]


def quiet_caller_turn_side_effects(handler) -> None:
    handler.update_call_messages = AsyncMock(return_value=True)
    if isinstance(handler, CallWebSocketHandler):
        handler._persist_reserved_call_message = AsyncMock(
            side_effect=lambda row, message, replaces: (row, None, replaces)
        )
        handler._publish_live_transcript = AsyncMock()
    handler._cp_persist_audio_history = AsyncMock()
    handler._cp_launch_kb_prefetch = MagicMock()
    handler._cp_launch_tool_prefetch = MagicMock()


async def speak_and_stop(handler, ms: int = 3000):
    payload = base64.b64encode(lin2ulaw(_pcm8k(ms))).decode()
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler], ids=["telephony", "web"])
async def test_the_media_voice_event_drives_native_caller_turns(make):
    handler = make()
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    assert handler.turn.caller_speaking is True
    assert handler.caller_turn.voice_active


async def test_a_finished_utterance_commits_and_asks_in_one_breath(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)

    await speak_and_stop(handler)

    assert sent(handler) == ["append", "input_audio_buffer.commit", "response.create"]


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("team", [False, True], ids=["solo", "team"])
async def test_resumed_speech_cannot_inherit_an_expired_recovery_budget(make_leg, team, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    if not team:
        h.assistant_config.teammates = []
    h.clock.advance(1)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn("А с приложением помогите разобраться", TurnPlacementEnum.NEW_TURN, None, False)
    h.debt.remedy_attempted = True
    await h._cp_run_caller_intents(h.caller_turn.voice_started())
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)

    async def send(payload):
        if provider_event(payload)["type"] == "input_audio_buffer.commit":
            await h._cp_tick_response_debt()

    ws = h.provider_ws
    ws.send.side_effect = send
    for intent in h.caller_turn.voice_ended():
        if isinstance(intent, ScoreEndpoint):
            await h._cp_run_caller_intents(h.caller_turn.endpoint_scored(intent.score_id, True, 0.99))
        else:
            await h._cp_run_caller_intent(intent)

    assert not h._reconnect_requested
    ws.close.assert_not_awaited()
    assert h.debt.owed_since > 0
    assert not h.debt.remedy_attempted
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_01K5ZQ7TKY16KYGXX44CAH61Z7",
            "content_index": 0,
            "transcript": "Вместо входа ошибка семнадцать. Как её убрать?",
        },
    )
    await h._cp_drain_history()
    assert h._cp_pending_caller_text() == (
        "А с приложением помогите разобраться\nВместо входа ошибка семнадцать. Как её убрать?"
    )


async def test_an_unfinished_utterance_is_left_open_instead_of_cut_off(monkeypatch):
    handler = manual_handler(monkeypatch, complete=False)

    await speak_and_stop(handler)

    assert "input_audio_buffer.commit" not in sent(handler)


async def test_a_committed_turn_records_the_latency_mark_the_dashboards_read(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)

    await speak_and_stop(handler)

    assert handler.state.turn_latency.vad_window_ms == MANUAL_ENDPOINT_SILENCE_MS
    assert handler.state.turn_latency.mark_first_audio(handler.clock.now(), HeardSourceEnum.PROVIDER) is not None


async def test_caller_audio_is_withheld_while_a_reply_we_want_is_in_flight(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)
    handler.provider_ws.reset_mock()

    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=2, track="inbound"))

    assert sent(handler) == []


async def test_withheld_input_waits_for_the_caller_after_the_reply_lands(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=2, track="inbound"))
    handler.provider_ws.reset_mock()

    await handler._cp_caller_turns_reply_finished()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=3, track="inbound"))
    assert sent(handler) == []
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=4, track="inbound"))

    assert set(sent(handler)) == {"append"}
    assert appended_audio(handler.provider_ws) == bytes(24000 * 2 * 2)


@pytest.mark.parametrize("make", [make_web_handler, make_call_handler], ids=["web", "telephony"])
async def test_a_failed_native_request_does_not_arm_a_words_hold_for_the_next_response(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=partial(make, clock=DrivenClock()))
    ws = handler.provider_ws
    handler._cp_words_owed = True
    assert await handler._cp_send_reply_request(ws, {"type": "response.create"})
    assert handler._cp_reply_awaits_words
    handler._cp_reply_awaits_words = False

    ws.state.name = "CLOSED"
    assert not await handler._cp_send_reply_request(ws, {"type": "response.create"})

    assert not handler._cp_reply_awaits_words
    ws.send.assert_awaited_once()
    ws.state.name = "OPEN"
    assert await handler._cp_send_reply_request(ws, {"type": "response.create"})
    assert handler._cp_reply_awaits_words
    assert sent(handler) == ["response.create", "response.create"]


async def test_a_turn_that_answered_is_never_reasked(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now
    await speak_and_stop(handler)
    await handler._cp_caller_turns_reply_started()
    handler.provider_ws.reset_mock()

    handler.clock.advance(1.2)
    await handler._cp_run_caller_intents(handler.caller_turn.tick())

    assert sent(handler) == []


@pytest.mark.parametrize("make", [make_web_handler, make_call_handler], ids=["web", "telephony"])
async def test_an_accepted_question_keeps_one_request_while_native_start_delivery_is_delayed(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=partial(make, clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_turns_frame(_pcm8k(3000), 8000)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)
    assert sent(handler).count("response.create") == 1
    await handler._cp_ingest_caller_transcript({"transcript": "Сколько стоит маникюр?"})

    for delay in (0.5, 0.7):
        handler.clock.advance(delay)
        await handler._cp_tick_caller_turns()
        await handler._cp_caller_turns_frame(bytes(320), 8000)

    assert sent(handler).count("response.create") == 1
    assert _caller_rows(handler) == ["Сколько стоит маникюр?"]
    await provider_sends(
        handler,
        native_response_created(handler, "resp_delayed_native_start"),
        _lifecycle_audio("resp_delayed_native_start"),
    )
    if make is make_web_handler:
        assert any(call.args[0].get("type") == "audio" for call in handler.send_to_browser.await_args_list)
    else:
        handler.telephony.send_audio.assert_awaited()


async def test_playing_an_injected_clip_puts_the_caller_engine_into_self_speaking(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    seen = []

    def send_chunk(pcm, rate, item_id):
        seen.append(handler.caller_turn.state)
        return True

    monkeypatch.setattr(type(handler), "_cp_send_audio_chunk", AsyncMock(side_effect=send_chunk))

    await handler._cp_play_pcm(SynthesizedSpeech(_pcm8k(40), ()), 8000, "вы на связи?", None, HeardSourceEnum.CHECK_IN)

    assert seen and all(state is CallerTurnState.SELF_SPEAKING for state in seen)
    assert handler.caller_turn.state is CallerTurnState.LISTENING


async def test_our_own_nudge_echo_never_earns_a_reply_on_the_carrier(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    await handler._cp_caller_turns_self_speech(True)

    await speak_and_stop(handler, ms=MANUAL_BARGE_IN_MIN_VOICE_MS - 20)
    assert handler._words_task is None
    assert not handler._cp_reply_awaits_words
    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
    await handler._cp_tick_caller_turns()

    assert sent(handler).count("response.create") == 0
    handler.telephony.send_audio.assert_not_awaited()
    handler.telephony.send_clear.assert_not_awaited()
    assert truncated_items(handler) == []
    assert handler.caller_turn.provisional_pending is False
    assert handler.caller_turn.state is not CallerTurnState.AWAITING_REPLY


async def test_the_carrier_leg_plays_its_clip_through_its_own_echo(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    chunks: list[bytes] = []

    def send_chunk(pcm, rate, item_id):
        chunks.append(pcm)
        return True

    monkeypatch.setattr(type(handler), "_cp_send_audio_chunk", AsyncMock(side_effect=send_chunk))
    clip = asyncio.create_task(
        handler._cp_play_pcm(
            SynthesizedSpeech(_pcm8k(1000), ()),
            8000,
            "Секунду, уточняю.",
            None,
            HeardSourceEnum.FILLER,
        )
    )
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()

    for _ in range(60):
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await asyncio.sleep(0)
        if clip.done():
            break

    assert await clip is True
    assert len(chunks) == 50
    handler.telephony.send_clear.assert_not_awaited()
    assert "response.create" not in sent(handler)


async def _speak_over_our_clip(handler):
    chunks: list[bytes] = []
    release = asyncio.Event()
    stop = handler._cp_stop_self_speech

    def stop_playback():
        stopped = stop()
        if stopped:
            release.set()
        return stopped

    handler._cp_stop_self_speech = stop_playback

    async def send_chunk(pcm, rate, item_id):
        chunks.append(pcm)
        if len(chunks) == 2:
            await release.wait()
        return True

    handler._cp_send_audio_chunk = AsyncMock(side_effect=send_chunk)
    clip = asyncio.create_task(
        handler._cp_play_pcm(
            SynthesizedSpeech(_pcm8k(1000), ()),
            8000,
            IDLE_REENGAGE_LINE,
            None,
            HeardSourceEnum.CHECK_IN,
        )
    )
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    for _ in range(5):
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
    await settle(handler)
    assert clip.done() is handler.caller_turn.reference_voice
    return clip, release


async def test_a_carrier_talk_over_commits_audio_without_requesting_an_answer_before_words(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))

    clip, release_clip = await _speak_over_our_clip(handler)
    assert not clip.done()
    assert "append" in sent(handler)
    assert sent(handler)[-1] == "input_audio_buffer.commit"
    assert "response.create" not in sent(handler)
    assert handler.caller_turn.provisional_pending is True
    assert handler._words_task is None
    assert not handler._cp_reply_awaits_words
    handler.telephony.send_audio.assert_not_awaited()
    handler.telephony.send_clear.assert_not_awaited()
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip


@pytest.mark.parametrize("reference_voice", [False, True])
@pytest.mark.parametrize("duplicate_words", [False, True], ids=["words-once", "duplicate-recognition"])
async def test_a_caller_talking_over_our_clip_requests_one_answer_only_after_validated_words(
    monkeypatch,
    duplicate_words,
    reference_voice,
):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler.caller_turn.reference_voice = reference_voice
    quiet_caller_turn_side_effects(handler)
    handler._cp_mark_turn_answered(handler._cp_caller_turns, None)
    clip, release_clip = await _speak_over_our_clip(handler)
    try:
        assert "response.create" not in sent(handler)
        assert handler._words_task is None
        assert not handler._cp_reply_awaits_words
        assert bool(handler.telephony.send_clear.await_count) is reference_voice
        assert handler.caller_turn.provisional_pending
        assert not handler.caller_turn.echo_free_input
        words = {
            "item_id": "input_caller_through_clip",
            "content_index": 0,
            "transcript": "подскажите сколько стоит маникюр",
            "incomplete": False,
        }
        await handler._cp_ingest_caller_transcript(words)
        if duplicate_words:
            await handler._cp_ingest_caller_transcript(words)
        assert sent(handler).count("response.create") == 1
        created = native_response_created(handler, "resp_validated_words")
        assert created["response"]["origin"]["caller_turn"] == handler._cp_caller_turns == 1
        await provider_sends(handler, created, _lifecycle_audio("resp_validated_words"))

        release_clip.set()
        assert await clip is False
        handler.telephony.send_clear.assert_awaited()
        handler.telephony.send_audio.assert_awaited()
        assert truncated_items(handler) == []
        assert sum(handler.state.caller_turn_reasons.values()) == 1
        assert handler.caller_turn.provisional_pending is False
    finally:
        release_clip.set()
        await asyncio.gather(clip, return_exceptions=True)


async def test_a_late_accepted_carrier_question_does_not_race_its_native_reply(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    await handler._cp_own_playout(True)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_turns_frame(_pcm8k(3000), 8000)
    await handler._cp_own_playout(False)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)
    assert handler.caller_turn.provisional_pending
    assert "response.create" not in sent(handler)
    handler.clock.advance(0.5)

    await handler._cp_ingest_caller_transcript({"transcript": "подскажите сколько стоит маникюр"})
    await handler._cp_tick_caller_turns()

    assert sent(handler).count("response.create") == 1
    assert _caller_rows(handler) == ["подскажите сколько стоит маникюр"]
    await provider_sends(
        handler,
        native_response_created(handler, "resp_late_carrier_question"),
        _lifecycle_audio("resp_late_carrier_question"),
    )
    handler.telephony.send_audio.assert_awaited()


@pytest.mark.parametrize("native_answer", [False, True], ids=["injected-check-in", "completed-native-answer"])
async def test_our_own_echo_through_our_clip_never_requests_or_cancels_an_answer(
    monkeypatch,
    lifecycle_leg,
    db_session,
    native_answer,
):
    leg = await lifecycle_leg(
        lambda clock: ParityLeg(
            "telephony",
            manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=clock)),
        )
    )
    handler = leg.h
    handler._cp_launch_kb_prefetch = MagicMock()
    handler._cp_launch_tool_prefetch = MagicMock()
    question = "Сколько бесплатных минут после регистрации?"
    echo = "После регистрации получите шестьдесят минут." if native_answer else IDLE_REENGAGE_LINE
    if native_answer:
        await speak_and_stop(handler)
        await handler._cp_ingest_caller_transcript({"transcript": question})
        await handler._cp_drain_history()
        audio = _lifecycle_audio("resp_echo_answer")
        audio["delta"] = base64.b64encode(b"\x10\x27" * 24000 * 4).decode()
        await provider_sends(
            handler,
            native_response_created(handler, "resp_echo_answer"),
            audio,
            _lifecycle_done("resp_echo_answer", echo),
        )
        await handler._cp_await_tail()
        origin = handler._cp_response_origins["resp_echo_answer"]
        assert origin.purpose is ResponsePurposeEnum.ANSWER
        assert origin.completion_status is CompletionStatusEnum.COMPLETED
        assert handler.debt.answered_by is origin
        assert handler._cp_last_accepted_answered
        assert handler.turn.still_reaching_the_caller()
        clears_before_echo = handler.telephony.send_clear.await_count
        await handler._cp_own_playout(True)
        await speak_and_stop(handler, ms=1000)
    else:
        handler._cp_mark_turn_answered(handler._cp_caller_turns, None)
        clears_before_echo = handler.telephony.send_clear.await_count
        clip, release_clip = await _speak_over_our_clip(handler)
    try:
        assert handler.caller_turn.provisional_pending
        assert sent(handler).count("response.create") == int(native_answer)
        audio_sends = handler.telephony.send_audio.await_count
        assert bool(audio_sends) is native_answer
        await handler._cp_ingest_caller_transcript({"transcript": echo})
        await handler._cp_flush_history()

        assert sent(handler).count("response.create") == int(native_answer)
        assert "response.cancel" not in sent(handler)
        assert handler._words_task is None
        assert handler.telephony.send_audio.await_count == audio_sends
        assert handler.telephony.send_clear.await_count == clears_before_echo
        assert truncated_items(handler) == []
        assert handler.caller_turn.provisional_pending is False
        assert sum(handler.state.caller_turn_reasons.values()) == int(native_answer)
        assert handler._cp_compensations[CompensationEnum.PROVISIONAL_TURN_RETRACTED.value] == 1
        assert not handler.debt.owed
        assert not handler._cp_owed_before_onset
        assert (
            await db_session.execute(
                select(Message.content)
                .where(Message.call_id == handler.call.id, Message.speaker == SpeakerEnum.CALLER)
                .order_by(Message.sequence)
            )
        ).scalars().all() == ([question] if native_answer else [])
        if native_answer:
            assert handler.debt.answered_by is origin
            assert handler._cp_last_accepted_answered
            assert handler._cp_response_origin_is_current(origin)
            assert handler.turn.still_reaching_the_caller()
            await handler._cp_own_playout(False)
        else:
            handler.telephony.send_audio.assert_not_awaited()
            assert not clip.done()
    finally:
        if not native_answer:
            handler._cp_self_speech_aborted = True
            release_clip.set()
            await clip


async def test_a_talk_over_without_words_lapses_without_requesting_or_cancelling_an_answer(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    clip, release_clip = await _speak_over_our_clip(handler)
    assert handler._words_task is None
    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
    await handler._cp_tick_caller_turns()

    assert "response.create" not in sent(handler)
    assert "response.cancel" not in sent(handler)
    handler.telephony.send_audio.assert_not_awaited()
    handler.telephony.send_clear.assert_not_awaited()
    assert truncated_items(handler) == []
    assert not clip.done()
    assert handler.caller_turn.provisional_pending is False
    assert handler._cp_compensations[CompensationEnum.PROVISIONAL_TURN_RETRACTED.value] == 1
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip


def team_handler(monkeypatch):
    handler = manual_handler(
        monkeypatch,
        complete=True,
        make=lambda: make_call_handler(clock=DrivenClock(), assistant_config=COORDINATOR),
    )
    quiet_caller_turn_side_effects(handler)
    return handler


async def test_a_team_talk_over_that_lapses_does_not_hold_the_next_reply(monkeypatch):
    handler = team_handler(monkeypatch)
    clip, release_clip = await _speak_over_our_clip(handler)

    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000)
    await handler._cp_tick_caller_turns()
    assert "response.create" not in sent(handler)
    assert handler._words_task is None
    assert not handler.caller_turn.provisional_pending
    await handler._cp_ingest_caller_transcript(
        {
            "item_id": "input_after_team_lapse",
            "content_index": 0,
            "transcript": "Сколько стоит маникюр?",
        }
    )
    assert sent(handler).count("response.create") == 1
    await provider_sends(
        handler,
        native_response_created(handler, "resp_next"),
        _lifecycle_audio("resp_next"),
    )

    assert not handler.turn.awaiting_words
    assert not handler.turn.held_deltas
    handler.telephony.send_audio.assert_awaited()
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip


async def test_a_response_from_before_lapsed_talk_over_cannot_answer_its_late_genuine_words(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    previous = native_response_created(handler, "resp_previous_question")
    clip, release_clip = await _speak_over_our_clip(handler)

    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000)
    await handler._cp_tick_caller_turns()
    assert handler.caller_turn.provisional_pending is False
    assert "response.create" not in sent(handler)
    handler.telephony.send_audio.assert_not_awaited()
    handler.telephony.send_clear.assert_not_awaited()
    assert not clip.done()
    await handler._cp_ingest_caller_transcript(
        {
            "item_id": "input_late_genuine_words",
            "content_index": 0,
            "transcript": "Какой адрес салона?",
        }
    )
    assert sent(handler).count("response.create") == 1
    assert previous["response"]["origin"]["caller_turn"] < handler._cp_caller_turns
    await provider_sends(handler, previous, _lifecycle_audio("resp_previous_question"))
    handler.telephony.send_audio.assert_not_awaited()
    assert handler._cp_response_origins["resp_previous_question"].retired
    await provider_sends(handler, native_response_created(handler, "resp_next"), _lifecycle_audio("resp_next"))
    handler.telephony.send_audio.assert_awaited()
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip


async def test_a_genuine_transcript_through_our_clip_stops_the_clip_and_gets_the_reply(
    monkeypatch,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(lambda **kwargs: ParityLeg("telephony", make_call_handler(**kwargs)))
    handler = manual_handler(monkeypatch, complete=True, make=lambda: leg.h)
    clip, release_clip = await _speak_over_our_clip(handler)
    assert "response.create" not in sent(handler)
    assert handler._words_task is None

    await handler._cp_ingest_caller_transcript(
        {
            "item_id": "item_CallerThroughClip1",
            "content_index": 0,
            "transcript": "да я здесь подскажите сколько стоит мой номер",
        }
    )

    await handler._cp_ingest_caller_transcript(
        {
            "item_id": "item_CallerThroughClip1",
            "content_index": 0,
            "transcript": "да я здесь подскажите сколько стоит маникюр",
        }
    )

    assert sent(handler).count("response.create") == 1
    release_clip.set()
    assert await clip is False
    handler.telephony.send_clear.assert_awaited()
    assert sum(handler.state.caller_turn_reasons.values()) == 1
    assert [message.content for message in handler.state.messages if message.speaker is SpeakerEnum.CALLER] == [
        "да я здесь подскажите сколько стоит маникюр"
    ]
    await handler._cp_drain_history()
    rows = await db_session.scalars(
        select(Message.content).where(
            Message.call_id == handler.call.id,
            Message.speaker == SpeakerEnum.CALLER,
        )
    )
    assert list(rows) == ["да я здесь подскажите сколько стоит маникюр"]


async def test_our_own_echo_transcribed_through_our_clip_is_dropped_and_the_clip_plays_on(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    clip, release_clip = await _speak_over_our_clip(handler)

    await handler._cp_ingest_caller_transcript({"transcript": IDLE_REENGAGE_LINE})

    assert sent(handler).count("response.create") == 0
    assert handler.caller_turn.provisional_pending is False
    assert not clip.done()
    handler.telephony.send_clear.assert_not_awaited()
    assert sum(handler.state.caller_turn_reasons.values()) == 0
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip
    assert all(m.content != IDLE_REENGAGE_LINE for m in handler.state.messages if m.speaker is SpeakerEnum.CALLER)


async def test_our_echo_transcribed_just_after_the_clip_ended_is_still_our_echo(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    clip, release_clip = await _speak_over_our_clip(handler)
    release_clip.set()
    await clip
    assert handler._cp_self_speech is None

    await handler._cp_ingest_caller_transcript({"transcript": IDLE_REENGAGE_LINE})

    assert sent(handler).count("response.create") == 0
    assert handler._words_task is None
    handler.telephony.send_audio.assert_not_awaited()
    assert handler.caller_turn.provisional_pending is False
    assert sum(handler.state.caller_turn_reasons.values()) == 0
    assert all(m.content != IDLE_REENGAGE_LINE for m in handler.state.messages if m.speaker is SpeakerEnum.CALLER)


async def test_a_line_we_spoke_long_ago_no_longer_masks_a_caller_who_repeats_it(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    clip, release_clip = await _speak_over_our_clip(handler)
    release_clip.set()
    await clip
    handler.clock.advance(SELF_ECHO_TAIL_SECONDS + 1)

    await handler._cp_ingest_caller_transcript({"transcript": IDLE_REENGAGE_LINE})

    assert sent(handler).count("response.create") == 1


PAUSE_ORDERS = pytest.mark.parametrize(
    "vad_closes_first",
    [False, True],
    ids=["verdict-while-speaking", "verdict-in-the-pause"],
)


async def test_the_web_leg_tells_the_browser_about_a_caller_who_barges_over_the_check_in(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_web_handler(clock=DrivenClock()))
    monkeypatch.setattr(type(handler), "_cp_send_audio_chunk", AsyncMock(return_value=True))
    clip = asyncio.create_task(
        handler._cp_play_pcm(
            SynthesizedSpeech(_web_speech_pcm24(3000), ()),
            24000,
            IDLE_REENGAGE_LINE,
            None,
            HeardSourceEnum.CHECK_IN,
        )
    )
    await asyncio.sleep(0)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)

    for _ in range(12):
        await handler._cp_caller_turns_frame(_web_speech_pcm24(1000), 24000)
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


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler], ids=["telephony", "web"])
async def test_a_media_leg_without_a_voice_source_fails_closed(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=make)
    echo_free_input = handler.caller_turn.echo_free_input

    with pytest.raises(RuntimeError, match="requires media-leg caller voice events"):
        await handler._cp_negotiate_caller_voice_source(
            voice_events=False,
            echo_free_input=not echo_free_input,
            reference_voice=False,
        )

    assert handler.caller_turn.echo_free_input is echo_free_input
    handler.provider_ws.send.assert_not_awaited()


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler], ids=["telephony", "web"])
@pytest.mark.parametrize("echo_free_input", [False, True], ids=["carrier-echo", "echo-free"])
async def test_a_media_leg_with_a_voice_source_preserves_its_echo_capability(monkeypatch, make, echo_free_input):
    handler = manual_handler(monkeypatch, complete=True, make=make)

    await handler._cp_negotiate_caller_voice_source(
        voice_events=True,
        echo_free_input=echo_free_input,
        reference_voice=False,
    )

    assert handler.caller_turn.echo_free_input is echo_free_input
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    assert handler.caller_turn.voice_active
    assert handler.turn.caller_speaking
    handler.provider_ws.send.assert_not_awaited()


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
    handler = make_call_handler()
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    old_session_gate, new_session_gate = threading.Event(), threading.Event()

    def gated(frames, rate, threshold):
        gate = old_session_gate if len(frames[0]) == 320 else new_session_gate
        gate.wait(2)
        return EndOfUtterance(complete=True, probability=0.9)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", gated)

    async def hear(handler, ms):
        payload = base64.b64encode(lin2ulaw(_pcm8k(ms))).decode()
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
        await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
        await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    await hear(handler, 20)
    orphaned = next(iter(handler._caller_side_tasks))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    handler._cp_init_caller_turns()
    await hear(handler, 40)
    handler.provider_ws.reset_mock()
    old_session_gate.set()
    await orphaned

    assert "input_audio_buffer.commit" not in sent(handler)

    new_session_gate.set()
    await settle(handler)


def _is_score(task) -> bool:
    return "_cp_score_endpoint" in repr(task.get_coro())


async def test_cancelling_caller_turn_tasks_reaches_every_score_in_flight(monkeypatch):
    handler = make_call_handler()
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    release = threading.Event()

    def gated(frames, rate, threshold):
        release.wait(2)
        return EndOfUtterance(complete=True, probability=0.9)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", gated)

    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    first = next(task for task in handler._caller_side_tasks if _is_score(task))
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)

    tasks = list(handler._caller_side_tasks)
    scores = [task for task in tasks if _is_score(task)]
    handler._cp_cancel_caller_turn_tasks()
    release.set()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert first in scores
    assert len(scores) == 2
    assert all(task.cancelled() for task in tasks)
    assert "input_audio_buffer.commit" not in sent(handler)


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler])
@pytest.mark.parametrize("probability", [0.2, 0.9], ids=["extended", "ordinary"])
@pytest.mark.parametrize("score_before_last_frame", [False, True])
async def test_the_monitor_settles_a_detected_pause_after_audio_frames_stop(
    monkeypatch,
    make,
    probability,
    score_before_last_frame,
):
    handler = manual_handler(monkeypatch, complete=False, make=lambda: make(clock=DrivenClock()))
    release = threading.Event()

    def scored(frames, rate, threshold):
        assert release.wait(2)
        return EndOfUtterance(complete=False, probability=probability)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", scored)
    if score_before_last_frame:
        release.set()
    await handler._cp_caller_turns_frame(_pcm8k(100), 8000)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    handler.clock.advance(MANUAL_SPECULATIVE_SILENCE_MS / 1000)
    await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
    if score_before_last_frame:
        await settle(handler)
    handler.clock.advance((MANUAL_ENDPOINT_SILENCE_MS - MANUAL_SPECULATIVE_SILENCE_MS) / 1000)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    handler.clock.advance(0.3)
    await handler._cp_caller_turns_frame(bytes(640), 8000)
    if score_before_last_frame:
        await settle(handler)
    assert handler.caller_turn.state is CallerTurnState.ENDPOINTING
    handler.provider_ws.reset_mock()

    async def monitor_wait(seconds):
        release.set()
        await settle(handler)
        if "input_audio_buffer.commit" in sent(handler) or handler.clock.now() >= 2.4:
            handler.state.finalized = True

    handler.clock.on_wait = monitor_wait
    try:
        await asyncio.wait_for(handler._cp_silence_monitor_loop(), 2)
        assert sent(handler) == ["input_audio_buffer.commit", "response.create"]
        assert _provider_messages(handler)[-1] == {
            "type": "response.create",
            "response": {"tool_choice": "auto", "instructions": ENDPOINT_UNCERTAIN_INSTRUCTIONS},
        }
        assert handler.caller_turn.state is CallerTurnState.AWAITING_REPLY
        assert handler.caller_turn.committed_reason is EndpointReasonEnum.CAP
    finally:
        release.set()
        await settle(handler)
        await handler.tool_runner.drain()
        await handler._cp_drain_costs()


async def test_a_reconnect_mid_reply_does_not_leave_the_caller_muted(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True)
    await speak_and_stop(handler)

    handler._cp_cancel_caller_turn_tasks()
    handler._cp_rebase_caller_turns()
    handler.provider_ws.reset_mock()
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=9, track="inbound"))

    assert sent(handler) == ["append"]


def reconnecting(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make(clock=DrivenClock()))
    handler.realtime = CascadeProvider()
    quiet_caller_turn_side_effects(handler)
    _wire_reconnect(ParityLeg("web" if make is make_web_handler else "telephony", handler))
    fresh = AsyncMock(reply=None)
    fresh.state = SimpleNamespace(name="OPEN")
    monkeypatch.setattr(
        "src.handlers.call_helpers.realtime_provider.CascadeProvider.open_session",
        AsyncMock(return_value=fresh),
    )
    return handler, fresh


async def caller_audio(handler, ms: int) -> None:
    if hasattr(handler, "_handle_media_event"):
        payload = base64.b64encode(lin2ulaw(_pcm8k(ms))).decode()
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    else:
        await handler._cp_caller_turns_frame(_web_speech_pcm24(ms), 24000)


def wire_types(ws) -> list[str]:
    return [
        "append" if call[0] == "append" else provider_event(call.args[0])["type"]
        for call in ws.method_calls
        if call[0] in {"append", "send"}
    ]


def appended_audio(ws) -> bytes:
    return b"".join(call.args[0] for call in ws.append.await_args_list)


BOTH_LEGS = pytest.mark.parametrize("make", [make_call_handler, make_web_handler], ids=["telephony", "web"])


@BOTH_LEGS
async def test_what_the_caller_says_over_the_reconnect_bridge_line_is_heard_in_the_new_session(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="Сколько стоит доставка?")]
    handler._cp_caller_turns = 1
    handler.debt.mark_answered(0, None)
    old = handler.provider_ws

    async def bridge_line(text, source, purpose):
        old.reset_mock()
        await _feed_a_turn(handler)
        return True

    handler._cp_play_reengagement = AsyncMock(side_effect=bridge_line)

    await handler._cp_reconnect_session()
    await settle(handler)

    handler._cp_play_reengagement.assert_awaited_once()
    assert handler._cp_compensations[CompensationEnum.CALLER_AUDIO_REPLAYED.value] == 1
    assert wire_types(old) == []
    kinds = wire_types(fresh)
    assert kinds.index("append") < kinds.index("input_audio_buffer.commit")
    assert kinds.count("input_audio_buffer.commit") == 1
    assert kinds.count("response.create") == 1
    assert kinds[-1] == "response.create"


@BOTH_LEGS
async def test_an_utterance_the_reconnect_cut_into_is_committed_whole_in_the_new_session(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await caller_audio(handler, 500)

    await handler._cp_reconnect_session()
    await caller_audio(handler, 400)
    await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
    handler.clock.advance(0.1)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)

    kinds = wire_types(fresh)
    assert kinds.count("input_audio_buffer.commit") == 1
    assert kinds.count("response.create") == 1
    assert kinds[-1] == "response.create"
    assert len(appended_audio(fresh)) >= len(_pcm8k(800)) * 3


@BOTH_LEGS
async def test_a_turn_the_old_session_never_transcribed_is_committed_again_in_the_new_one(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    await _feed_a_turn(handler)
    assert sent(handler)[-2:] == ["input_audio_buffer.commit", "response.create"]

    await handler._cp_reconnect_session()
    await settle(handler)

    kinds = wire_types(fresh)
    assert kinds.index("append") < kinds.index("input_audio_buffer.commit")
    assert kinds.count("input_audio_buffer.commit") == 1
    assert kinds.count("response.create") == 1
    assert kinds[-1] == "response.create"


@pytest.mark.parametrize("during_reconnect", [False, True])
async def test_a_talk_over_that_lapsed_is_never_replayed_into_the_new_session(monkeypatch, during_reconnect):
    handler, fresh = reconnecting(monkeypatch, make_call_handler)
    handler._cp_mark_turn_answered(handler._cp_caller_turns, None)
    clip, release_clip = await _speak_over_our_clip(handler)

    async def expire():
        handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000)
        await handler._cp_tick_caller_turns()

    if during_reconnect:
        configure = handler._cp_push_session

        async def configure_after_expiry(ws, message):
            await configure(ws, message)
            await expire()

        handler._cp_push_session = configure_after_expiry
    else:
        await expire()
    handler._cp_self_speech_aborted = True
    release_clip.set()
    await clip

    await handler._cp_reconnect_session()
    await settle(handler)

    assert "input_audio_buffer.commit" not in wire_types(fresh)
    assert "response.create" not in wire_types(fresh)
    assert handler._cp_compensations[CompensationEnum.CALLER_AUDIO_REPLAYED.value] == 0


@BOTH_LEGS
async def test_reconnect_counts_only_audio_still_retained_after_configuration(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    handler._cp_replay.max_seconds = 0.2
    await spoken_turn(handler, 1.0, 0.99)
    configure = handler._cp_push_session

    async def speak_during_configuration(ws, message):
        await configure(ws, message)
        await spoken_turn(handler, 1.0, 0.99)

    handler._cp_push_session = speak_during_configuration
    await handler._cp_reconnect_session()
    await settle(handler)

    assert 0 < len(appended_audio(fresh)) <= 24000 * 2 * 0.2
    assert wire_types(fresh).count("input_audio_buffer.commit") == 1
    leg = ParityLeg("web" if make is make_web_handler else "telephony", handler)
    before = leg.caller_lines()
    await provider_sends(
        handler,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_unheard_reconnect_prefix",
            "transcript": "Нужен мастер на завтра",
        },
    )
    await settle(handler)

    assert leg.caller_lines() == before
    assert not any(row.speaker is SpeakerEnum.CALLER for row in handler.state.messages)
    assert handler._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1


@BOTH_LEGS
async def test_a_reconnect_remainder_needs_clarification_before_authorizing_an_instruction(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    leg = ParityLeg("web" if make is make_web_handler else "telephony", handler)
    decide = handler._launch_control_decision = MagicMock()
    handler._cp_repeat_unclear_transcript = AsyncMock()
    for _ in range(2):
        await _feed_a_turn(handler)
    await provider_sends(
        handler,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "input_before_reconnect",
            "transcript": "нужно пять лицензий",
        },
    )
    assert len(handler._cp_replay.segments()) == 1
    before = leg.caller_lines()
    decisions = decide.call_count

    await handler._cp_reconnect_session()
    await settle(handler)
    assert "input_audio_buffer.commit" in wire_types(fresh)
    await provider_sends(
        handler,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item-replayed",
            "transcript": "нет десять",
        },
    )
    await handler._cp_await_tail()

    handler._cp_repeat_unclear_transcript.assert_awaited_once()
    assert leg.caller_lines() == before
    assert decide.call_count == decisions
    assert handler._cp_compensations[CompensationEnum.TRANSCRIPT_AMBIGUOUS.value] == 1


@BOTH_LEGS
async def test_fresh_words_after_a_reconnect_are_heard_when_the_doubtful_remainder_was_silent(monkeypatch, make):
    handler, fresh = reconnecting(monkeypatch, make)
    handler._launch_control_decision = MagicMock()
    handler._cp_repeat_unclear_transcript = AsyncMock()
    await _feed_a_turn(handler)
    rate = handler.caller_turn.rate
    await handler._cp_run_caller_intents(
        [
            ForwardCallerAudio((bytes(rate // 50 * 2),) * 5, rate, 0),
            CommitCallerTurn(EndpointReasonEnum.CAP, 0.5, handler.clock.now(), 0, False, 0.0),
            RequestReply(False),
        ]
    )
    await settle(handler)
    await provider_sends(
        handler,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item-before-the-drop",
            "transcript": "нужно пять лицензий",
        },
    )

    await handler._cp_reconnect_session()
    await settle(handler)
    assert "input_audio_buffer.commit" in wire_types(fresh)
    await _feed_a_turn(handler)
    await provider_sends(
        handler,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item-after-the-drop",
            "transcript": "и ещё одну",
        },
    )
    await handler._cp_await_tail()

    handler._cp_repeat_unclear_transcript.assert_not_awaited()
    assert ParityLeg("web" if make is make_web_handler else "telephony", handler).caller_lines()[-1] == "и ещё одну"


async def test_each_rung_of_the_ladder_is_scored_against_its_own_threshold(monkeypatch):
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
    return [provider_event(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def _pushing_handler(monkeypatch):
    handler = make_call_handler()
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state = SimpleNamespace(name="OPEN")
    handler.tools_executor = AsyncMock()
    handler.tools_executor.build_tools_list = AsyncMock(return_value=[])
    handler.assistant_config.amplua = "neutral"
    handler.system_message = "Чистый системный промпт"
    return handler


async def test_a_mid_call_config_push_preserves_the_native_profile_and_customer_prompt(monkeypatch):
    handler = _pushing_handler(monkeypatch)

    await handler._cp_push_active_config()
    await handler._cp_push_active_config()

    first, second = _payloads(handler)
    assert first == second
    assert set(second["session"]) == {"voice", "amplua", "instructions", "tools", "assistant"}
    assert second["session"]["voice"] == handler.assistant_config.voice
    assert second["session"]["amplua"] == "neutral"
    assert second["session"]["tools"] == []
    facts = build_call_facts_section(handler._cp_caller_number)
    assert second["session"]["instructions"] == f"Чистый системный промпт\n\n{facts}\n\n{NO_EXTERNAL_WRITES_RULE}"


async def test_the_greeting_config_preserves_call_facts_and_write_capabilities(monkeypatch):
    handler = _pushing_handler(monkeypatch)
    handler.state.waiting_for_initial_greeting = True

    await handler._cp_push_active_config()

    (payload,) = _payloads(handler)
    facts = build_call_facts_section(handler._cp_caller_number)
    assert payload["session"]["instructions"] == f"Чистый системный промпт\n\n{facts}\n\n{NO_EXTERNAL_WRITES_RULE}"


async def test_a_reconnected_session_receives_the_complete_native_profile(monkeypatch):
    handler = _pushing_handler(monkeypatch)

    await handler._cp_push_active_config()
    (initial,) = _payloads(handler)
    fresh = AsyncMock(reply=None)
    fresh.state = SimpleNamespace(name="OPEN")
    handler.provider_ws = fresh
    await handler._cp_push_session(fresh, handler.system_message)

    (payload,) = _payloads(handler)
    assert payload == initial
    assert set(payload["session"]) == {"voice", "amplua", "instructions", "tools", "assistant"}


async def test_a_failed_score_returns_the_turn_to_the_ladder_instead_of_wedging_it(monkeypatch):

    def boom(frames, rate, threshold):
        raise ValueError("odd byte count")

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.score_caller_window", boom)
    handler = make_call_handler()
    handler.clock = DrivenClock()
    handler.caller_turn.clock = handler.clock.now

    await speak_and_stop(handler)

    assert handler.caller_turn.score_in_flight is None
    assert handler.caller_turn.state is CallerTurnState.ENDPOINTING


async def _turn_through_the_vad(handler) -> None:
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    for _ in range(3):
        handler.clock.advance(0.16)
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
    handler.clock.advance(0.1)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)


async def _feed_a_turn(handler) -> None:
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    for _ in range(3):
        handler.clock.advance(0.16)
        if hasattr(handler, "_handle_media_event"):
            await handler._handle_media_event(
                TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound")
            )
        else:
            await handler._cp_caller_turns_frame(_web_speech_pcm24(1000), 24000)
    await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
    handler.clock.advance(0.1)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)


@pytest.mark.parametrize("transcript_first", [False, True], ids=["response-first", "transcript-first"])
async def test_on_the_web_leg_a_turn_that_carried_no_words_is_never_answered(monkeypatch, transcript_first):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_web_handler(clock=DrivenClock()))
    leg = ParityLeg("web", handler)
    handler.state.waiting_for_initial_greeting = False
    handler._cp_reply_text = "Стоимость — 9 900 рублей в месяц."
    await handler._cp_own_playout(True)
    await _feed_a_turn(handler)

    if not transcript_first:
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_wordless"}})
    await leg.caller_says("")
    if not transcript_first:
        await _lifecycle_event(leg, _lifecycle_audio("resp_wordless"))
        await _lifecycle_event(leg, _lifecycle_done("resp_wordless", "Ответ на пустую реплику."))
    await handler._cp_await_tail()

    assert leg.audio_bytes() == b""
    assert (await leg.assistant_lines()) == []
    assert handler.debt.answered_turn == handler._cp_caller_turns
    assert handler._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert _caller_rows(handler) == []

    await _feed_a_turn(handler)
    await leg.caller_says("Как к вам пройти?")
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_real_words"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_real_words"))
    await _lifecycle_event(leg, _lifecycle_done("resp_real_words", "Мы на улице Ленина, дом семь."))
    await handler._cp_await_tail()

    assert leg.audio_bytes()
    assert (await leg.assistant_lines()) == ["Мы на улице Ленина, дом семь."]
    assert _caller_rows(handler) == ["Как к вам пройти?"]
    assert not any(
        payload.get("type") == "conversation.item.truncate" and payload.get("item_id") == "item_resp_real_words"
        for payload in _payloads(handler)
    )


async def test_a_turn_that_carried_real_words_is_still_answered(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_web_handler(clock=DrivenClock()))
    handler.state.waiting_for_initial_greeting = False
    await handler._cp_own_playout(True)
    await _feed_a_turn(handler)
    handler.turn.mark_provider_event("response.created")

    await handler._cp_ingest_caller_transcript({"transcript": "а сколько это стоит"})

    assert handler.turn.gate_audio("item_real", "AAAA") is None
    assert _caller_rows(handler) == ["а сколько это стоит"]


async def _one_frame(handler) -> None:
    payload = base64.b64encode(lin2ulaw(_pcm8k(1000))).decode()
    await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=1, track="inbound"))
    await settle(handler)


def _caller_rows(handler) -> list[str]:
    return [m.content for m in handler.state.messages if m.speaker is SpeakerEnum.CALLER]


@asynccontextmanager
async def _carrier_turn_handler(monkeypatch, create_call):
    call_row = await create_call()
    handler = manual_handler(
        monkeypatch,
        complete=True,
        make=lambda: make_call_handler(clock=DrivenClock(), call=call_row),
    )
    handler.call_id = str(call_row.id)
    handler.assistant_config.workspace_id = call_row.workspace_id
    handler.state.waiting_for_initial_greeting = False
    try:
        yield handler
    finally:
        handler._cp_cancel_caller_turn_tasks()


async def test_the_leg_s_playout_signal_parks_the_carrier_engine_and_frees_it_with_a_vad_reset(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_reset_caller_voice_source = AsyncMock()
    handler._cp_reply_text = "Здравствуйте! Чем могу помочь?"

    await handler._cp_own_playout(True)
    assert handler.caller_turn.state is CallerTurnState.SELF_SPEAKING
    await handler._cp_own_playout(False)

    assert handler.caller_turn.state is CallerTurnState.LISTENING
    handler._cp_reset_caller_voice_source.assert_awaited_once()
    assert handler._cp_reply_reference[0] == "Здравствуйте! Чем могу помочь?"


async def test_playback_end_preserves_caller_pcm_and_vad_continuity_on_both_legs(monkeypatch):
    for make, native, finish_before_frame, finish_ms, onset_delay_ms in product(
        (make_web_handler, make_call_handler),
        (False, True),
        (False, True),
        (40, 150, 300),
        (0, 200),
    ):
        handler = manual_handler(monkeypatch, make=partial(make, clock=DrivenClock()))
        handler.state.waiting_for_initial_greeting = False
        leg = ParityLeg("web" if make is make_web_handler else "telephony", handler)
        vad = handler.voice_probe.vad if leg.name == "web" else CallerVad()
        reset = MagicMock(side_effect=vad.reset)
        handler._cp_reset_caller_voice_source = AsyncMock(side_effect=reset)
        change = handler._cp_own_playout if native else handler._cp_caller_turns_self_speech
        await change(True)
        frames = []
        try:
            for index in range(1, 71 + onset_delay_ms // 10):
                frame = bytes([index, 0]) * 240
                frames.append(frame)
                handler.clock.advance(0.01)
                if finish_before_frame and index * 10 == finish_ms:
                    await change(False)
                await handler._cp_caller_turns_frame(frame, 24000)
                if event := vad.observe(onset_delay_ms < index * 10 <= onset_delay_ms + 600, 10):
                    await handler._cp_caller_vad_event(event)
                if not finish_before_frame and index * 10 == finish_ms:
                    await change(False)
            await settle(handler)
            forwarded = appended_audio(handler.provider_ws)
            expected = frames
            if leg.name == "telephony" and finish_ms < onset_delay_ms + MANUAL_SPEECH_ONSET_MS:
                retained = max(0, finish_ms // 10 - int(finish_before_frame) - MANUAL_SPEECH_LOOKBACK_MS // 10)
                expected = frames[retained:]
                reset.assert_called_once()
            assert forwarded == b"".join(expected), (leg.name, native, finish_before_frame, finish_ms, onset_delay_ms)
            assert sent(handler).count("input_audio_buffer.commit") == 1
            if leg.name == "web":
                reset.assert_not_called()
                assert sent(handler).count("response.create") == 1
                assert not any(
                    call.args[0].get("type") == "stop_playback" for call in handler.send_to_browser.await_args_list
                )
            elif finish_ms > onset_delay_ms + MANUAL_SPEECH_ONSET_MS:
                reset.assert_not_called()
                assert sent(handler).count("response.create") == 0
                handler.telephony.send_clear.assert_not_awaited()
                await provider_sends(
                    handler,
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": "item_playback_end_correction",
                        "transcript": "Нет, двенадцать",
                    },
                )
                await settle(handler)
                assert sent(handler).count("response.create") == 1
        finally:
            handler._cp_cancel_caller_turn_tasks()


async def test_inside_our_playout_our_own_words_are_dropped_and_the_caller_s_are_answered(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_reset_caller_voice_source = AsyncMock()
    handler._cp_reply_text = "Здравствуйте! Чем могу помочь?"
    await handler._cp_own_playout(True)

    await _turn_through_the_vad(handler)
    assert handler.caller_turn.provisional_pending
    assert sent(handler).count("input_audio_buffer.commit") == 1
    assert sent(handler).count("response.create") == 0
    assert handler._words_task is None
    await handler._cp_ingest_caller_transcript({"transcript": "Здравствуйте, чем могу помочь"})
    assert _caller_rows(handler) == []
    assert sent(handler).count("response.create") == 0
    assert "response.cancel" not in sent(handler)
    handler.telephony.send_audio.assert_not_awaited()

    await _turn_through_the_vad(handler)
    await handler._cp_ingest_caller_transcript({"transcript": "хочу записаться на стрижку"})

    assert _caller_rows(handler) == ["хочу записаться на стрижку"]
    assert sent(handler).count("response.create") == 1


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("resolution", ["echo", "caller", "timeout"])
@pytest.mark.parametrize("created_first", [False, True])
async def test_an_unheard_reply_waits_for_carrier_speech_resolution(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    resolution,
    created_first,
):
    lifecycle = await lifecycle_leg(make_leg)
    h = manual_handler(monkeypatch, True, lambda: lifecycle.h)
    leg = ParityLeg(lifecycle.name, h)
    h.caller_turn.echo_free_input = False
    h._cp_launch_kb_prefetch = MagicMock()
    h._cp_reply_text = "Здравствуйте! Чем могу помочь?"
    await h._cp_own_playout(True)
    response_id = "resp_before_carrier_words"
    created = native_response_created(h, response_id)
    if created_first:
        await _lifecycle_event(leg, created)
    await h._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    if not created_first:
        await _lifecycle_event(leg, created)
    pcm = b"\x00\x20" * 480
    wire = await deliver_native_audio(leg, monkeypatch, response_id, pcm)
    await _lifecycle_event(leg, _lifecycle_done(response_id, "Ответ на предыдущий вопрос"))
    assert h.turn.held_deltas
    assert leg.audio_bytes() == b""
    assert not await h._cp_release_patience_now()
    await _feed_a_turn(h)
    assert h.caller_turn.provisional_pending
    assert "response.create" not in sent(h)
    assert "response.cancel" not in sent(h)
    assert h._words_task is None
    assert not h._cp_response_origins[response_id].retired
    assert leg.audio_bytes() == b""
    if resolution == "timeout":
        h.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
        await h._cp_tick_caller_turns()
    else:
        await h._cp_ingest_caller_transcript(
            {
                "item_id": "item_carrier_resolution",
                "transcript": h._cp_reply_text if resolution == "echo" else "Нет, нужно четырнадцать лицензий",
            }
        )
    await settle(h)
    await h._cp_drain_history()
    assert sent(h).count("response.create") == (1 if resolution == "caller" else 0)
    assert h._cp_response_origins[response_id].retired is (resolution == "caller")
    assert leg.audio_bytes() == (b"" if resolution == "caller" else wire)
    assert await leg.assistant_lines() == ([] if resolution == "caller" else ["Ответ на предыдущий вопрос"])
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("resolution", ["echo", "caller", "timeout"])
async def test_an_injected_answer_waits_for_carrier_speech_resolution(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    resolution,
):
    lifecycle = await lifecycle_leg(make_leg)
    h = manual_handler(monkeypatch, True, lambda: lifecycle.h)
    leg = ParityLeg(lifecycle.name, h)
    h.caller_turn.echo_free_input = False
    h._cp_launch_kb_prefetch = MagicMock()
    h._cp_reply_text = "Здравствуйте! Чем могу помочь?"
    await h._cp_own_playout(True)
    await h._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    text = "Ответ на предыдущий вопрос"
    speech = SynthesizedSpeech(b"\x00\x20" * (h._cp_audio_rate // 2), ())
    playback = asyncio.create_task(
        h._cp_play_prepared_reengagement(
            text,
            speech,
            h._cp_caller_turns,
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        )
    )
    try:
        await asyncio.sleep(0)
        assert leg.audio_bytes() == b""
        await _feed_a_turn(h)
        assert h.caller_turn.provisional_pending
        assert leg.audio_bytes() == b""
        if resolution == "timeout":
            h.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
            await h._cp_tick_caller_turns()
        else:
            await h._cp_ingest_caller_transcript(
                {
                    "item_id": "item_injected_resolution",
                    "transcript": h._cp_reply_text if resolution == "echo" else "Нет, нужно четырнадцать лицензий",
                }
            )
        assert await playback is (resolution != "caller")
    finally:
        playback.cancel()
        await asyncio.gather(playback, return_exceptions=True)
    await settle(h)
    await h._cp_drain_history()
    assert bool(leg.audio_bytes()) is (resolution != "caller")
    assert await leg.assistant_lines() == ([] if resolution == "caller" else [text])
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("caller", ["Здравствуйте", "Здравствуйте, чем могу помочь", "счет в личном кабинете"])
async def test_a_caller_who_answers_from_silence_with_our_own_words_is_still_heard(caller, monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_reply_text = "Счёт в личном кабинете." if "счет" in caller else "Здравствуйте! Чем могу помочь?"
    handler._cp_reply_reference = (handler._cp_reply_text, handler.clock.now() + 3.0)

    await _turn_through_the_vad(handler)
    assert not handler.caller_turn.provisional_pending
    await handler._cp_ingest_caller_transcript({"transcript": caller})
    await provider_sends(handler, reply_created("resp_repeat"), _lifecycle_audio("resp_repeat"))

    assert _caller_rows(handler) == [caller]
    handler.telephony.send_audio.assert_awaited()


async def test_end_decided_while_the_caller_talks_over_our_reply_is_deferred(monkeypatch, caller_finished):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_apply_end = AsyncMock()
    synthesize = AsyncMock(return_value=None)
    monkeypatch.setattr(handler, "_cp_synthesize_reengagement", synthesize)
    await handler._cp_own_playout(True)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    assert handler.caller_turn.listening_through_own_speech
    assert not handler._cp_caller_speaking
    assert handler.debt.answered_turn != handler._cp_caller_turns

    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_not_awaited()
    synthesize.assert_not_awaited()
    caller_finished.assert_not_awaited()
    handler.telephony.send_audio.assert_not_awaited()


def _provider_messages(handler) -> list[dict]:
    return [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]


async def test_a_cap_marks_endpoint_uncertainty_without_disabling_normal_tools(monkeypatch):
    handler = manual_handler(monkeypatch, complete=False, make=lambda: make_call_handler(clock=DrivenClock()))

    await speak_and_stop(handler)
    handler.clock.advance((CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS) / 1000 + 0.1)
    await handler._cp_tick_caller_turns()
    await settle(handler)

    requests = [m for m in _provider_messages(handler) if m["type"] == "response.create"]
    assert requests == [
        {
            "type": "response.create",
            "response": {"tool_choice": "auto", "instructions": ENDPOINT_UNCERTAIN_INSTRUCTIONS},
        }
    ]
    assert sent(handler)[-2:] == ["input_audio_buffer.commit", "response.create"]
    assert handler._cp_compensations[CompensationEnum.ENDPOINT_UNCERTAIN.value] == 1


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler], ids=["telephony", "web"])
async def test_endpoint_uncertainty_belongs_only_to_its_native_reply_request(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make(clock=DrivenClock()))
    rate = handler._cp_audio_rate
    frame = b"\x00\x00" * (rate // 50)

    await handler._cp_run_caller_intent(NotifyCallerSpeaking(True))
    await handler._cp_run_caller_intent(ForwardCallerAudio((frame,) * 50, rate, 50))
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.CAP, 0.0, 0.0, 0, False, 0.0))
    await handler._cp_run_caller_intent(RequestReply(True))
    await handler._cp_run_caller_intent(NotifyCallerSpeaking(True))
    await handler._cp_run_caller_intent(ForwardCallerAudio((frame,) * 40, rate, 40))
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, False, 0.0))
    await handler._cp_run_caller_intent(RequestReply(False))

    wire = _provider_messages(handler)
    assert [m["type"] for m in wire] == [
        "input_audio_buffer.commit",
        "response.create",
        "input_audio_buffer.commit",
        "response.create",
    ]
    assert wire[1]["response"] == {"tool_choice": "auto", "instructions": ENDPOINT_UNCERTAIN_INSTRUCTIONS}
    assert wire[3] == {"type": "response.create"}
    assert handler._cp_standing_whispers is None


async def test_a_turn_the_detector_finished_is_answered_with_a_plain_reply_request(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))

    await _turn_through_the_vad(handler)

    requests = [m for m in _provider_messages(handler) if m["type"] == "response.create"]
    assert requests == [{"type": "response.create"}]


async def test_a_late_transcript_of_a_lapsed_echo_turn_is_still_dropped_as_our_words(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_reset_caller_voice_source = AsyncMock()
    handler._cp_reply_text = "Здравствуйте! Чем могу помочь?"
    await handler._cp_own_playout(True)
    await _turn_through_the_vad(handler)
    await handler._cp_own_playout(False)
    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
    await _one_frame(handler)
    assert not handler.caller_turn.provisional_pending

    await handler._cp_ingest_caller_transcript({"transcript": "Здравствуйте, чем могу помочь"})

    assert _caller_rows(handler) == []
    assert sent(handler).count("response.create") == 0
    assert "response.cancel" not in sent(handler)
    assert handler._words_task is None
    handler.telephony.send_audio.assert_not_awaited()


@pytest.mark.parametrize("old_transcript_first", [False, True])
async def test_a_new_repetition_does_not_inherit_an_orphan_turns_echo_authority(
    old_transcript_first,
    monkeypatch,
    create_call,
):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        line = "Счёт в личном кабинете."
        handler._cp_reply_text = line
        await handler._cp_own_playout(True)
        await _turn_through_the_vad(handler)
        handler._cp_replay.bind_input("input_old_echo")
        await handler._cp_own_playout(False)
        handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.01)
        await _one_frame(handler)
        assert not handler.caller_turn.provisional_pending
        assert handler._cp_orphan_until > handler.clock.now()

        await _turn_through_the_vad(handler)
        handler._cp_replay.bind_input("input_new_caller")
        assert handler.clock.now() <= handler._cp_reply_reference[1]
        old = {"item_id": "input_old_echo", "transcript": "счет в личном кабинете"}
        new = {"item_id": "input_new_caller", "transcript": "счет в личном кабинете"}
        for event in (old, new) if old_transcript_first else (new, old):
            await handler._cp_ingest_caller_transcript(event)

        assert _caller_rows(handler) == [new["transcript"]]
        assert sent(handler).count("response.create") == 1


async def test_a_late_genuine_transcript_of_a_lapsed_turn_is_answered_at_once(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_reset_caller_voice_source = AsyncMock()
    handler._cp_reply_text = "Здравствуйте! Чем могу помочь?"
    await handler._cp_own_playout(True)
    await _turn_through_the_vad(handler)
    await handler._cp_own_playout(False)
    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
    await _one_frame(handler)
    assert sent(handler).count("response.create") == 0

    await handler._cp_ingest_caller_transcript(
        {"transcript": "здравствуйте, я хотела бы записаться на стрижку в пятницу"}
    )
    await provider_sends(handler, native_response_created(handler, "resp_orphan"), _lifecycle_audio("resp_orphan"))

    assert _caller_rows(handler) == ["здравствуйте, я хотела бы записаться на стрижку в пятницу"]
    assert sent(handler).count("response.create") == 1
    handler.telephony.send_audio.assert_awaited()
    assert handler.caller_turn.state is CallerTurnState.AWAITING_REPLY


async def test_a_fresh_provisional_confirmation_does_not_redrive_an_older_orphan(monkeypatch, quiet_handler):
    handler = quiet_handler(
        manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    )
    handler._cp_reset_caller_voice_source = AsyncMock()
    await handler._cp_own_playout(True)
    await _turn_through_the_vad(handler)
    handler.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
    await _one_frame(handler)
    assert not handler.caller_turn.provisional_pending
    assert handler._cp_orphan_until > handler.clock.now()
    await _turn_through_the_vad(handler)
    assert handler.caller_turn.provisional_pending
    assert handler.caller_turn.state is CallerTurnState.SELF_SPEAKING
    assert handler._cp_orphan_until > handler.clock.now()
    assert sent(handler).count("response.create") == 0
    assert handler._words_task is None

    await handler._cp_ingest_caller_transcript({"transcript": "фамилия не лукина а лунева"})
    await settle(handler)

    assert _caller_rows(handler) == ["фамилия не лукина а лунева"]
    assert sent(handler).count("response.create") == 1
    await provider_sends(
        handler,
        native_response_created(handler, "resp_confirmed_provisional"),
        _lifecycle_audio("resp_confirmed_provisional"),
    )
    handler.telephony.send_audio.assert_awaited()


def test_after_the_greeting_a_call_we_placed_is_told_to_reintroduce_itself_and_a_received_one_not_to(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler.call.direction = CallDirectionEnum.OUTGOING
    assert handler._cp_greeting_follow_up_whisper() == OUTBOUND_REINTRO_WHISPER
    handler.call.direction = CallDirectionEnum.INCOMING
    assert handler._cp_greeting_follow_up_whisper() == NO_REGREET_WHISPER


async def test_a_caller_who_asks_us_to_wait_gets_reassurance_instead_of_a_farewell(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x10\x27" * 800, ()))
    spoken: list[str] = []
    handler._cp_play_reengagement = AsyncMock(side_effect=lambda text, source, purpose: spoken.append(text) or True)

    await _turn_through_the_vad(handler)
    await handler._cp_ingest_caller_transcript({"transcript": "секундочку, сейчас посмотрю календарь"})
    assert not handler._cp_holding
    receipt = _lifecycle_done("resp_native_hold", "")
    receipt["response"]["output"] = []
    receipt["control"] = {"action": "stay", "target": None, "actions": [], "intent": "hold"}
    await provider_sends(handler, reply_created("resp_native_hold"))
    assert not handler._cp_holding
    await provider_sends(handler, receipt)
    await handler._cp_await_tail()
    assert handler._cp_holding is True
    assert handler.debt.answered_turn == handler._cp_caller_turns
    decision = handler._cp_response_origins["resp_native_hold"].control
    assert decision is not None and decision.intent is CallerIntentEnum.HOLD
    assert handler._cp_compensations[CompensationEnum.HOLD_GRANTED.value] == 1
    assert not handler.telephony.send_audio.await_count

    await handler._maybe_idle_reengage(20.0, 30.0)
    assert spoken == []
    await handler._maybe_idle_reengage(TIMEOUTS.HOLD_REASSURE_AT, 30.0)
    assert spoken == [HOLD_REASSURE_LINE]

    handler.clock.advance(LIMITS.HOLD_SILENCE_TIMEOUT + 1)
    assert handler._cp_holding is False
    await handler._cp_ingest_caller_transcript({"transcript": "подождите ещё минутку"})
    await provider_sends(handler, receipt)
    await handler._cp_await_tail()
    assert not handler._cp_holding
    assert handler._cp_response_origins["resp_native_hold"].control is decision
    assert handler._cp_compensations[CompensationEnum.HOLD_GRANTED.value] == 1


async def test_without_a_hold_request_the_check_in_is_the_usual_one(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    spoken: list[str] = []
    handler._cp_play_reengagement = AsyncMock(side_effect=lambda text, source, purpose: spoken.append(text) or True)

    await _turn_through_the_vad(handler)
    await handler._cp_ingest_caller_transcript({"transcript": "хочу записаться на стрижку"})
    handler._cp_mark_turn_answered(handler._cp_caller_turns, None)
    await handler._maybe_idle_reengage(20.0, 30.0)

    assert spoken == [IDLE_REENGAGE_LINE]
    assert handler._cp_holding is False


async def test_a_caller_we_have_not_answered_hears_a_filler_not_a_check_in(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    spoken: list[str] = []
    handler._cp_play_reengagement = AsyncMock(side_effect=lambda text, source, purpose: spoken.append(text) or True)

    await _turn_through_the_vad(handler)
    await handler._cp_ingest_caller_transcript({"transcript": "хочу записаться на стрижку"})
    await handler._maybe_idle_reengage(20.0, 30.0)

    assert spoken and spoken[0] in TOOL_FILLER_LINES
    assert handler.debt.owed_since


def _speak_the_line(handler, line):
    async def prepared(text, pcm, turn, source, purpose):
        return await line(text, source, purpose)

    handler._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00" * 200, ()))
    handler._cp_play_reengagement = AsyncMock(side_effect=line)
    handler._cp_play_prepared_reengagement = prepared


async def test_a_goodbye_the_caller_talks_over_cancels_the_hangup(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))

    async def barged(text, source, purpose):
        handler._cp_caller_turns += 1
        return False

    _speak_the_line(handler, barged)
    handler._cp_apply_end = AsyncMock()
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)

    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_not_awaited()
    assert handler._cp_compensations[CompensationEnum.END_CANCELLED_BY_CALLER.value] == 1


async def test_a_goodbye_nobody_interrupts_ends_the_call_after_a_short_grace(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    _speak_the_line(handler, AsyncMock(return_value=True))
    handler._cp_apply_end = AsyncMock()
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)

    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_awaited_once()
    assert CompensationEnum.END_CANCELLED_BY_CALLER.value not in (handler._cp_compensations or {})


async def test_an_afterthought_inside_the_grace_after_the_goodbye_cancels_the_hangup(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    _speak_the_line(handler, AsyncMock(return_value=True))
    handler._cp_apply_end = AsyncMock()
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)

    async def speak_up(_seconds):
        handler._cp_caller_turns += 1

    handler.clock.on_wait = speak_up
    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_not_awaited()
    assert handler._cp_compensations[CompensationEnum.END_CANCELLED_BY_CALLER.value] == 1


async def _cap_cut(handler, fragment: str) -> None:
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.CAP, 0.0, 0.0, 0, False, 0.0))
    await handler._cp_ingest_caller_transcript({"transcript": fragment})


@pytest.mark.parametrize("resume_first", [False, True])
async def test_a_fragment_the_cap_cut_is_rejoined_whichever_order_the_events_arrive(monkeypatch, resume_first):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    handler._cp_send_provider = AsyncMock()
    resume = CallerResumedAfterCommit(EndpointReasonEnum.CAP, 180.0, None)

    if resume_first:
        await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.CAP, 0.0, 0.0, 0, False, 0.0))
        await handler._cp_run_caller_intent(resume)
        await handler._cp_ingest_caller_transcript({"transcript": "мы занимаемся"})
    else:
        await _cap_cut(handler, "мы занимаемся")
        await handler._cp_run_caller_intent(resume)
    assert _caller_rows(handler) == ["мы занимаемся"]

    await handler._cp_ingest_caller_transcript({"transcript": "ремонтом квартир"})

    committed = [c.args[1] for c in handler._persist_reserved_call_message.await_args_list]
    assert committed[-1].content == "мы занимаемся ремонтом квартир"
    assert committed[-1].turn is TurnPlacementEnum.OPEN_TURN


async def test_a_growing_prefix_transcript_is_never_doubled_when_rejoined(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    handler._cp_send_provider = AsyncMock()
    await _cap_cut(handler, "мы занимаемся")
    await handler._cp_run_caller_intent(CallerResumedAfterCommit(EndpointReasonEnum.CAP, 180.0, None))
    assert _caller_rows(handler) == ["мы занимаемся"]

    await handler._cp_ingest_caller_transcript({"transcript": "мы занимаемся ремонтом квартир"})

    committed = [c.args[1] for c in handler._persist_reserved_call_message.await_args_list]
    assert committed[-1].content == "мы занимаемся ремонтом квартир"
    assert committed[-1].turn is TurnPlacementEnum.OPEN_TURN


async def test_a_sentence_cut_twice_is_rejoined_twice(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    handler._cp_send_provider = AsyncMock()
    await _cap_cut(handler, "мы занимаемся")
    await handler._cp_run_caller_intent(CallerResumedAfterCommit(EndpointReasonEnum.CAP, 180.0, None))
    assert _caller_rows(handler) == ["мы занимаемся"]
    await handler._cp_ingest_caller_transcript({"transcript": "ремонтом"})
    assert _caller_rows(handler) == ["мы занимаемся ремонтом"]
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.CAP, 0.0, 0.0, 0, False, 0.0))
    await handler._cp_run_caller_intent(CallerResumedAfterCommit(EndpointReasonEnum.CAP, 180.0, None))

    await handler._cp_ingest_caller_transcript({"transcript": "квартир в Москве"})

    committed = [c.args[1] for c in handler._persist_reserved_call_message.await_args_list]
    assert committed[-1].content == "мы занимаемся ремонтом квартир в Москве"
    assert committed[-1].turn is TurnPlacementEnum.OPEN_TURN


async def test_a_stale_resume_never_glues_itself_onto_an_unrelated_later_turn(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    handler._cp_send_provider = AsyncMock()
    await _cap_cut(handler, "мы занимаемся")
    await handler._cp_run_caller_intent(CallerResumedAfterCommit(EndpointReasonEnum.CAP, 180.0, None))
    await handler._cp_commit_caller_turn("а сколько это стоит", TurnPlacementEnum.NEW_TURN, None, False)

    await handler._cp_ingest_caller_transcript({"transcript": "и когда можно начать"})

    committed = [c.args[1] for c in handler._persist_reserved_call_message.await_args_list]
    assert committed[-1].content == "и когда можно начать"
    assert committed[-1].turn is TurnPlacementEnum.NEW_TURN


async def test_a_resume_that_is_not_a_cap_cut_never_rejoins(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    quiet_caller_turn_side_effects(handler)
    await handler._cp_commit_caller_turn("мы занимаемся", TurnPlacementEnum.NEW_TURN, None, False)

    await handler._cp_run_caller_intent(CallerResumedAfterCommit(EndpointReasonEnum.RESCORE, 180.0, 2))
    await handler._cp_ingest_caller_transcript({"transcript": "а сколько это стоит"})

    committed = [c.args[1] for c in handler._persist_reserved_call_message.await_args_list]
    assert committed[-1].content == "а сколько это стоит"
    assert committed[-1].turn is TurnPlacementEnum.NEW_TURN


async def test_an_afterthought_after_the_models_own_goodbye_cancels_the_hangup(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    leg = ParityLeg("telephony", handler)
    await _lifecycle_event(leg, native_response_created(handler, "resp_goodbye"))
    await _lifecycle_event(leg, _lifecycle_audio("resp_goodbye"))
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    handler.debt.mark_answered(handler._cp_caller_turns, None)

    async def speak_up(_seconds):
        handler._cp_caller_turns += 1

    handler.clock.on_wait = speak_up
    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_not_awaited()
    handler._cp_play_reengagement.assert_not_awaited()
    assert handler._cp_compensations[CompensationEnum.END_CANCELLED_BY_CALLER.value] == 1


async def test_the_models_own_goodbye_still_ends_the_call_when_nobody_speaks(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    handler.debt.mark_answered(handler._cp_caller_turns, None)

    await handler._apply_end_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_apply_end.assert_awaited_once()
    handler._cp_play_reengagement.assert_not_awaited()
    assert CompensationEnum.END_CANCELLED_BY_CALLER.value not in (handler._cp_compensations or {})


async def test_a_retraction_during_the_transfer_announcement_cancels_the_transfer(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    monkeypatch.setattr(type(handler), "_cp_can_escalate", property(lambda self: True))

    async def retracted(text, source, purpose):
        handler._cp_caller_turns += 1
        return False

    handler._cp_play_reengagement = AsyncMock(side_effect=retracted)
    handler._cp_apply_escalate = AsyncMock()

    await handler._apply_escalate_decision()

    handler._cp_apply_escalate.assert_not_awaited()
    assert handler._cp_compensations[CompensationEnum.ESCALATE_CANCELLED_BY_CALLER.value] == 1


async def test_an_opt_out_is_recorded_and_confirmed_without_ending_mid_settlement(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler.call.direction = CallDirectionEnum.OUTGOING
    handler.call.called_number = "+79991234567"
    handler.call.outgoing_number = "+74950000000"
    recorded = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.record_opt_out", recorded)
    spoken: list[str] = []
    handler._cp_play_reengagement = AsyncMock(side_effect=lambda text, source, purpose: spoken.append(text) or True)
    handler._cp_apply_end = AsyncMock()

    assert (await handler._cp_dispatch_side_action(SideActionEnum.OPT_OUT, MagicMock())) is True
    assert (await handler._cp_dispatch_side_action(SideActionEnum.OPT_OUT, MagicMock())) is False

    recorded.assert_awaited_once()
    assert recorded.await_args.args[1] == "+79991234567"
    assert recorded.await_args.args[3] == OPT_OUT_REASON_CALLER_REQUEST
    assert spoken == [OPT_OUT_CONFIRM_LINE]
    handler._cp_apply_end.assert_not_awaited()
    assert handler._cp_compensations[CompensationEnum.OPT_OUT.value] == 1


async def test_web_opt_out_acknowledges_without_recording_or_ending_mid_settlement(monkeypatch):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_web_handler(clock=DrivenClock()))
    recorded = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.record_opt_out", recorded)
    spoken: list[str] = []
    handler._cp_play_reengagement = AsyncMock(side_effect=lambda text, source, purpose: spoken.append(text) or True)
    handler._cp_apply_end = AsyncMock()

    assert (await handler._cp_dispatch_side_action(SideActionEnum.OPT_OUT, MagicMock())) is True

    recorded.assert_not_awaited()
    assert spoken == [OPT_OUT_ACKNOWLEDGED_LINE]
    handler._cp_apply_end.assert_not_awaited()


@pytest.mark.parametrize(
    "spoken,caller",
    [
        ("Записать вас на завтра в три часа?", "На завтра в четыре часа"),
        ("Записать вас на завтра в три часа?", "На завтра в три часа не надо"),
        ("Записать вас на завтра в три часа?", "Нет, на завтра в три часа"),
        ("Запись на завтра не нужна", "Запись на завтра нужна"),
        ("Врач Петров принимает завтра в три часа", "Врач Иванов принимает завтра в три часа"),
        ("Педикюр стоит 2500 рублей.", "Педикюр стоит две тысячи шестьсот рублей"),
        ("Педикюр стоит 2500 рублей.", "Нет, педикюр стоит две тысячи пятьсот рублей"),
        ("Педикюр стоит 2500 рублей.", "Две тысячи пятьсот рублей"),
        ("До 12 лет стрижка стоит 800 рублей.", "До тринадцати лет стрижка стоит восемьсот рублей"),
        ("До 12 лет стрижка стоит 800 рублей.", "До двенадцати лет стрижка стоит девятьсот рублей"),
        ("Нужны кабинеты 21.", "Нужны кабинеты двадцать, один"),
        ("Нужны кабинеты двадцать, один.", "Нужны кабинеты 21"),
        ("Номер 120.", "Номер сто. Двадцать"),
        ("Нужен номер 120.", "Нужен номер сто. Двадцать"),
        ("Нужен номер сто. Двадцать.", "Нужен номер 120"),
        ("3", "три"),
        ("35 рублей", "тридцать пять рублей"),
    ],
)
async def test_echo_matching_preserves_corrections_and_refusals(spoken, caller, monkeypatch, create_call):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        handler._cp_reply_text = spoken
        await handler._cp_own_playout(True)
        await _turn_through_the_vad(handler)

        await handler._cp_ingest_caller_transcript({"transcript": caller})

        assert _caller_rows(handler) == [caller]
        assert sent(handler).count("response.create") == 1


@pytest.mark.parametrize(
    "spoken,caller",
    [
        ("Записать вас на завтра в три часа?", "на завтра в три часа"),
        ("Записать вас на завтра в три часа?", "вас на завтра"),
        ("Записать вас на завтра в три часа?", "Записать вас на завтра"),
        ("Счёт в личном кабинете.", "счет в личном кабинете"),
        ("Счёт и чек за прошлый месяц можно посмотреть в личном кабинете.", "чек за прошлый месяц можно посмотреть"),
        ("Вы найдёте счёт в личном кабинете.", "счет в личном кабинете"),
        ("Тридцать пять рублей, оплата картой.", "тридцать пять рублей"),
        ("Цена тридцать пять рублей, оплата картой.", "тридцать пять рублей"),
        ("Педикюр стоит 2500 рублей.", "педикюр стоит две тысячи пятьсот рублей"),
        ("Педикюр стоит 2500 рублей.", "стоит две тысячи пятьсот рублей"),
        (
            "Детская стрижка для детей до 12 лет стоит 800 рублей.",
            "детская стрижка для детей до двенадцати лет стоит восемьсот рублей",
        ),
    ],
)
@pytest.mark.parametrize("playout_ended", [False, True])
async def test_exact_echo_fragments_still_cost_no_caller_turn(spoken, caller, playout_ended, monkeypatch, create_call):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        handler._cp_reply_text = spoken
        await handler._cp_own_playout(True)
        await _turn_through_the_vad(handler)
        if playout_ended:
            await handler._cp_own_playout(False)
            handler.clock.advance(0.95)

        await handler._cp_ingest_caller_transcript({"transcript": caller})

        assert _caller_rows(handler) == []
        assert sent(handler).count("response.create") == 0
        assert "response.cancel" not in sent(handler)
        assert handler._words_task is None
        handler.telephony.send_audio.assert_not_awaited()


@pytest.mark.parametrize("injected_reference", [False, True])
@pytest.mark.parametrize("delay", [0, SELF_ECHO_TAIL_SECONDS + 0.1])
@pytest.mark.parametrize(
    "spoken,caller",
    [
        ("Педикюр стоит 2500 рублей.", "педикюр стоит 2500 рублей"),
        ("Счёт в личном кабинете.", "счет в личном кабинете"),
        ("Педикюр стоит 2500 рублей.", "педикюр стоит две тысячи пятьсот рублей"),
        (
            "Детская стрижка для детей до 12 лет стоит 800 рублей.",
            "детская стрижка для детей до двенадцати лет стоит восемьсот рублей",
        ),
    ],
)
async def test_repetition_on_the_free_floor_is_a_caller_turn(
    injected_reference,
    delay,
    spoken,
    caller,
    monkeypatch,
    create_call,
):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        handler._cp_reply_text = spoken
        await handler._cp_own_playout(True)
        await handler._cp_own_playout(False)
        if injected_reference:
            handler._cp_echo_reference = handler._cp_reply_reference
            handler._cp_reply_reference = None
        handler.clock.advance(delay)
        await _turn_through_the_vad(handler)
        assert not handler.caller_turn.provisional_pending
        assert handler.clock.now() > handler._cp_orphan_until

        await handler._cp_ingest_caller_transcript({"transcript": caller})

        assert _caller_rows(handler) == [caller]
        assert sent(handler).count("response.create") == 1


@pytest.mark.parametrize("playout_ended", [False, True])
@pytest.mark.parametrize("caller", ["счет в личном кабинете", "нет счет в личном кабинете"])
async def test_browser_repetition_of_injected_speech_is_kept(playout_ended, caller, monkeypatch):
    handler = manual_handler(monkeypatch, make=lambda: make_web_handler(clock=DrivenClock()))
    handler.state.waiting_for_initial_greeting = False
    line = "Счёт в личном кабинете."
    handler._cp_self_speech = line
    await handler._cp_caller_turns_self_speech(True)
    if playout_ended:
        handler._cp_self_speech = None
        handler._cp_echo_reference = (line, handler.clock.now() + SELF_ECHO_TAIL_SECONDS)
        await handler._cp_caller_turns_self_speech(False)

    await _feed_a_turn(handler)
    await handler._cp_ingest_caller_transcript({"transcript": caller})

    assert _caller_rows(handler) == [caller]
    assert sent(handler).count("response.create") == 1
    handler._cp_cancel_caller_turn_tasks()


async def test_a_late_transcript_never_releases_audio_over_the_next_utterance(monkeypatch, create_call):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        await handler._cp_own_playout(True)
        await _turn_through_the_vad(handler)
        await handler._cp_own_playout(False)
        await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)

        await handler._cp_ingest_caller_transcript({"transcript": "Сколько стоит приём специалиста?"})
        assert sent(handler).count("response.create") == 1
        await handler._cp_dispatch_provider_event(native_response_created(handler, "late-reply"))
        handler.telephony.send_audio.reset_mock()
        await handler._cp_dispatch_provider_event(
            {
                "type": "response.output_audio.delta",
                "response_id": "late-reply",
                "item_id": "late-answer",
                "delta": base64.b64encode(b"\x10\x27" * 2400).decode(),
            }
        )

        assert handler.caller_turn.voice_active
        assert handler.turn.caller_speaking
        handler.telephony.send_audio.assert_not_awaited()


@pytest.mark.parametrize("make", [make_call_handler, make_web_handler])
async def test_authoritative_caller_speech_rejects_a_late_response_on_both_legs(monkeypatch, make):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make(clock=DrivenClock()))
    handler.state.waiting_for_initial_greeting = False
    await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)

    async def receive_audio(item):
        await provider_sends(
            handler,
            reply_created(item),
            {
                "type": "response.output_audio.delta",
                "item_id": "item_" + item,
                "response_id": item,
                "delta": base64.b64encode(b"\x10\x27" * 2400).decode(),
            },
        )

    def audible():
        if make is make_call_handler:
            return handler.telephony.send_audio.await_count > 0
        return any(c.args[0].get("type") == "audio" for c in handler.send_to_browser.call_args_list)

    await receive_audio("late-response")
    assert not audible()
    assert handler.caller_turn.voice_active
    await handler._cp_caller_turns_frame(b"\x00" * 32000, 8000)
    await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle(handler)
    await provider_sends(
        handler,
        {"type": "response.done", "response": {"id": "late-response", "status": "cancelled", "output": []}},
    )
    quiet_caller_turn_side_effects(handler)
    await handler._cp_ingest_caller_transcript({"transcript": "Какой адрес офиса?"})
    await receive_audio("current-response")
    assert audible()
    handler._cp_cancel_caller_turn_tasks()


@pytest.mark.parametrize("action", ["end", "escalate"])
@pytest.mark.parametrize("playback_succeeded", [True, False])
@pytest.mark.parametrize("speech_ends", [False, True])
async def test_an_unresolved_afterthought_cancels_the_action(
    action,
    playback_succeeded,
    speech_ends,
    monkeypatch,
    create_call,
):
    async with _carrier_turn_handler(monkeypatch, create_call) as handler:
        handler.debt.mark_answered(handler._cp_caller_turns - 1, None)
        handler.assistant_config.forward_phone_number = "+79991234567"
        handler.assistant_config.enabled_builtin_tools = [BuiltinToolEnum.TRANSFER]
        handler.call.call_sid = "afterthought-call"

        async def speak_through_line(text, source, purpose):
            await handler._cp_own_playout(True)
            await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
            handler.clock.advance(1)
            if speech_ends:
                await _turn_through_the_vad(handler)
            await handler._cp_own_playout(False)
            return playback_succeeded

        _speak_the_line(handler, speak_through_line)

        async def tick(seconds):
            await handler._cp_tick_caller_turns()

        handler.clock.on_wait = tick
        await handler._apply_control_decision(ControlOutcome(ControlAction(action), None, None), None)

        assert handler.caller_turn.voice_active is not speech_ends
        assert not handler.hangup_state.requested
        handler.telephony_control.terminate_call.assert_not_awaited()
        handler.telephony_control.transfer_call.assert_not_awaited()
        assert handler.state.monitoring is False
        assert handler._cp_compensations[f"{action}_cancelled_by_caller"] == 1


async def _no_wait(seconds):
    return None


@pytest.mark.parametrize("action", ["end", "escalate"])
async def test_an_echo_that_lapsed_before_the_line_never_cancels_the_action(monkeypatch, action):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)
    handler.assistant_config.forward_phone_number = "+79991234567"
    handler.assistant_config.enabled_builtin_tools = [BuiltinToolEnum.TRANSFER]
    handler.call.call_sid = "stale-orphan-call"
    handler._cp_orphan_until = handler.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
    _speak_the_line(handler, AsyncMock(return_value=True))
    handler._cp_apply_end = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    handler.clock.on_wait = _no_wait

    await handler._apply_control_decision(ControlOutcome(ControlAction(action), None, None), None)

    assert (handler._cp_compensations or {}).get(f"{action}_cancelled_by_caller") is None
    getattr(handler, f"_cp_apply_{action}").assert_awaited_once()


@pytest.mark.parametrize("action", ["end", "escalate"])
async def test_speech_that_lapses_while_the_line_plays_cancels_the_action(monkeypatch, action):
    handler = manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=DrivenClock()))
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)
    handler.assistant_config.forward_phone_number = "+79991234567"
    handler.assistant_config.enabled_builtin_tools = [BuiltinToolEnum.TRANSFER]
    handler.call.call_sid = "fresh-orphan-call"

    async def lapse_through_line(text, source, purpose):
        handler._cp_orphan_until = handler.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
        return True

    _speak_the_line(handler, lapse_through_line)
    handler._cp_apply_end = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    handler.clock.on_wait = _no_wait

    await handler._apply_control_decision(ControlOutcome(ControlAction(action), None, None), None)

    assert handler._cp_caller_turns == 0
    assert handler._cp_compensations[f"{action}_cancelled_by_caller"] == 1
    getattr(handler, f"_cp_apply_{action}").assert_not_awaited()


async def test_an_opt_out_retries_failed_storage(monkeypatch, test_user, db_session):
    handler = make_call_handler()
    handler.call.direction = CallDirectionEnum.OUTGOING
    handler.call.called_number = "+79991234567"
    handler.call.outgoing_number = "+74950000000"
    handler.assistant_config.workspace_id = test_user.workspace_id
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    attempts = 0

    async def fail_once(workspace_id, phone_number, call_id, reason):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("storage unavailable")
        await record_opt_out(workspace_id, phone_number, None, reason)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.record_opt_out", fail_once)
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await handler._cp_opt_out()
    handler._cp_play_reengagement.assert_not_awaited()

    assert await handler._cp_opt_out()
    assert not await handler._cp_opt_out()
    assert attempts == 2
    row = (await db_session.execute(select(DoNotCallNumber))).scalar_one()
    assert row.phone == handler.call.called_number
    handler._cp_play_reengagement.assert_awaited_once()
    handler._cp_apply_end.assert_not_awaited()


async def test_racing_opt_outs_confirm_only_once_after_storage(monkeypatch):
    handler = make_call_handler()
    handler.call.direction = CallDirectionEnum.OUTGOING
    handler.call.called_number = "+79991234567"
    handler.call.outgoing_number = "+74950000000"
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    both_writing = asyncio.Barrier(2)

    async def record(workspace_id, phone_number, call_id, reason):
        handler._cp_play_reengagement.assert_not_awaited()
        await both_writing.wait()

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.record_opt_out", record)
    results = await asyncio.wait_for(asyncio.gather(handler._cp_opt_out(), handler._cp_opt_out()), 2)

    assert sorted(results) == [False, True]
    handler._cp_play_reengagement.assert_awaited_once()
    handler._cp_apply_end.assert_not_awaited()


@pytest.mark.parametrize("completed_first", [False, True], ids=["cut-during-greeting", "delivered-greeting"])
async def test_rejected_opening_echo_leaves_the_first_caller_question_to_its_owner(
    monkeypatch,
    lifecycle_leg,
    db_session,
    completed_first,
):
    leg = await lifecycle_leg(
        lambda clock: ParityLeg("telephony", manual_handler(monkeypatch, make=lambda: make_call_handler(clock=clock)))
    )
    h = leg.h
    h._cp_launch_kb_prefetch = MagicMock()
    h._cp_launch_tool_prefetch = MagicMock()
    h.caller_turn.reference_voice = True
    greeting = "Здравствуйте! Чем занимается ваш бизнес?"
    h.clock.advance(1.0)
    await h._cp_trigger_opening_line(h.provider_ws, greeting)
    audio = _lifecycle_audio("resp_opening_echo")
    audio["delta"] = base64.b64encode(b"\x10\x27" * 24000 * 4).decode()
    waiting_at_history = []
    commit = h._cp_commit_assistant_turn

    async def persist(text, citations, interrupted):
        waiting_at_history.append(h.state.waiting_for_initial_greeting)
        await commit(text, citations, interrupted)

    monkeypatch.setattr(h, "_cp_commit_assistant_turn", persist)
    h.clock.advance(0.1)
    await provider_sends(h, native_response_created(h, "resp_opening_echo"), audio)
    if completed_first:
        await provider_sends(h, _lifecycle_done("resp_opening_echo", greeting))
        await h._cp_await_tail()
        assert waiting_at_history == [False]
    h.clock.advance(0.25)
    h._cp_reply_text = greeting
    await h._cp_own_playout(True)
    await speak_and_stop(h, ms=1000)
    await h._cp_own_playout(False)
    assert h.caller_turn.provisional_pending
    await h._cp_ingest_caller_transcript({"transcript": greeting})
    await h._cp_flush_history()
    assert sent(h).count("response.create") == 1
    if not completed_first:
        await provider_sends(h, _lifecycle_done("resp_opening_echo", greeting))
    await h._cp_settle_response_debt()
    assert h.debt.owed is not completed_first
    question = "Какая абонентская плата?"
    await speak_and_stop(h)
    await h._cp_ingest_caller_transcript({"transcript": question})
    await h._cp_drain_history()
    assert sent(h).count("response.create") == 2
    rows = await db_session.scalars(
        select(Message.content).where(Message.call_id == h.call.id, Message.speaker == SpeakerEnum.CALLER)
    )
    assert rows.all() == [question]


async def test_rejected_acoustic_input_recovers_the_original_native_answer(
    monkeypatch,
    lifecycle_leg,
    db_session,
    subtests,
):
    async def scenario(completed_first, empty):
        leg = await lifecycle_leg(
            lambda clock: ParityLeg(
                "telephony",
                manual_handler(monkeypatch, complete=True, make=lambda: make_call_handler(clock=clock)),
            )
        )
        h = leg.h
        h._cp_launch_kb_prefetch = MagicMock()
        h._cp_launch_tool_prefetch = MagicMock()
        h.caller_turn.reference_voice = True
        h.assistant_config = h.assistant_config.model_copy(update={"teammates": COORDINATOR.teammates})
        h._launch_control_decision = CallWebSocketHandler._launch_control_decision.__get__(h)
        h._cp_classify = AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None))
        question = "Сколько бесплатных минут после регистрации?"
        answer = "После регистрации получите шестьдесят минут."
        await speak_and_stop(h)
        await h._cp_ingest_caller_transcript({"transcript": question})
        await h._cp_drain_history()
        audio = _lifecycle_audio("resp_acoustic_cut")
        audio["delta"] = base64.b64encode(b"\x10\x27" * 24000 * 4).decode()
        await provider_sends(h, native_response_created(h, "resp_acoustic_cut"), audio)
        if completed_first:
            await provider_sends(h, _lifecycle_done("resp_acoustic_cut", answer))
            await h._cp_await_tail()
        h._cp_reply_text = answer
        await h._cp_own_playout(True)
        await speak_and_stop(h, ms=1000)
        await h._cp_own_playout(False)
        assert h.caller_turn.provisional_pending
        assert h._cp_response_origins["resp_acoustic_cut"].retired
        if not completed_first:
            await provider_sends(h, _lifecycle_done("resp_acoustic_cut", answer))
        assert sent(h).count("response.create") == 1
        await h._cp_ingest_caller_transcript({"transcript": "" if empty else answer})
        await h._cp_flush_history()
        assert sent(h).count("response.create") == 2
        assert not h.caller_turn.provisional_pending
        for index in range(2):
            await _feed_a_turn(h)
            await h._cp_ingest_caller_transcript({"transcript": ""})
            await h._cp_flush_history()
            assert h.debt.owed
            assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 2 + index
        response = "resp_acoustic_recovered"
        await provider_sends(h, native_response_created(h, response))
        assert await h._cp_composed_route(response) is None
        await provider_sends(
            h,
            _lifecycle_audio(response),
            _lifecycle_done(response, answer),
        )
        await h._cp_await_tail()
        await h._cp_drain_history()
        assert h.debt.answered_by is h._cp_response_origins[response]
        assert not h.debt.owed
        assert (await leg.assistant_lines())[-1] == answer
        assert leg.audio_bytes()
        h.clock.advance(10.0)
        await h._cp_own_playout(False)
        assert not h.turn.still_reaching_the_caller()
        await _feed_a_turn(h)
        await h._cp_ingest_caller_transcript({"transcript": ""})
        await h._cp_flush_history()
        assert not h.debt.owed
        assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 3
        assert (
            await db_session.scalars(
                select(Message.content).where(
                    Message.call_id == h.call.id,
                    Message.speaker == SpeakerEnum.CALLER,
                )
            )
        ).all() == [question]
        assert not any(origin.dispatched_tool for origin in h._cp_response_origins.values())

    for completed_first, empty in product((False, True), repeat=2):
        with subtests.test(completed_first=completed_first, empty=empty):
            await scenario(completed_first, empty)
