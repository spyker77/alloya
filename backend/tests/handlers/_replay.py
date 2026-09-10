import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import websockets
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler

from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.state import CallState
from src.handlers.web_call import WebCallHandler, WebCallState


class _Tape:
    def __init__(self, events: list[dict], drop_at_end: bool = False) -> None:
        self._raw = [orjson.dumps(e).decode() for e in events]
        self.sent: list[dict] = []
        self.state = SimpleNamespace(name="OPEN")
        self._drop_at_end = drop_at_end  # after the events, raise as if the provider socket died mid-session

    async def send(self, message: str) -> None:
        self.sent.append(orjson.loads(message))

    async def close(self) -> None:
        self.state.name = "CLOSED"

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for raw in self._raw:
            yield raw
        if self._drop_at_end:
            raise websockets.ConnectionClosedError(None, None)

    def truncates(self) -> list[dict]:
        return [m for m in self.sent if m.get("type") == "conversation.item.truncate"]


_WEB_CHUNK = base64.b64encode(b"hi").decode()  # opaque audio (OPENAI provider forwards it verbatim)
_PCM24 = base64.b64encode(b"\x00\x01" * 240).decode()  # 480 B PCM16 @ 24kHz — valid input for the μ-law normalize
_EMPTY_RESPONSE = {"type": "response.done", "response": {"output": []}}


def _replay_config() -> SimpleNamespace:
    return SimpleNamespace(
        teammates=[],
        workspace_id=None,
        name="Replay",
        description=None,
        specialty=None,
        voice="marina",
        system_prompt="Помогай по доступным фактам",
    )


def _audio(item_id: str, delta: str) -> dict:
    return {"type": "response.output_audio.delta", "item_id": item_id, "delta": delta}


def _web_handler(realtime) -> WebCallHandler:
    h = make_web_handler(
        session_id="replay-web",
        state=WebCallState(session_id="replay-web"),
        assistant_config=_replay_config(),
        clock=DrivenClock(),
        _cp_provider_vad_forced=True,
    )
    h.state.waiting_for_initial_greeting = False  # skip the VAD-enable task
    h.tool_names = frozenset({"end_call"})
    h.realtime = realtime  # explicit per test: the adapter IS the thing under test (meters_audio_seconds/speaks_pcm)
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h.send_to_browser = AsyncMock()
    return h


def _telephony_handler() -> CallWebSocketHandler:
    h = make_call_handler(
        call_id="replay-tel",
        state=CallState(),
        assistant_config=_replay_config(),
        clock=DrivenClock(),
        _cp_provider_vad_forced=True,
    )
    h.state.latest_media_timestamp = 1000  # carrier media clock (set by the media stream in production)
    h.realtime = YandexRealtimeProvider()
    h.recorder = None
    h.live_manager = None
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h.websocket = AsyncMock()
    h.finalize_call_once = AsyncMock()
    return h


def _spoken(text: str) -> dict:
    return {
        "type": "response.done",
        "response": {"output": [{"type": "message", "content": [{"type": "output_audio", "transcript": text}]}]},
    }


def _caller_said(text: str) -> dict:
    return {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}


def _drive_clock(h) -> DrivenClock:
    return h.clock


def _web_spoken(h) -> list[str]:
    return [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]


def _telephony_spoken(h) -> list[str]:
    return [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]


def _delivery_leg(leg: str) -> tuple[object, str, object]:
    if leg == "web":
        return _web_handler(OpenAIRealtimeProvider()), _WEB_CHUNK, _web_spoken
    return _telephony_handler(), _PCM24, _telephony_spoken  # same control plane, different transport


async def _lifecycle_event(leg, event):
    await leg.h._cp_dispatch_provider_event(orjson.dumps(event).decode())


def _lifecycle_audio(response_id, kind="response.output_audio.delta"):
    return {
        "type": kind,
        "response_id": response_id,
        "item_id": f"item_{response_id}",
        "delta": base64.b64encode(b"\x01\x00" * 24000).decode(),
    }


def _lifecycle_done(response_id, text):
    return {
        "type": "response.done",
        "response": {
            "id": response_id,
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "id": f"item_{response_id}",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_audio",
                            "transcript": text,
                            "annotations": [{"type": "file_citation", "file_id": "file-price", "filename": "Цены"}],
                        }
                    ],
                }
            ],
            "usage": {"output_token_details": {"text_tokens": 7, "audio_tokens": 3}},
        },
    }
