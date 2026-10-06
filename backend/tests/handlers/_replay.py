import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import websockets

from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.state import CallState
from src.handlers.web_call import WebCallHandler, WebCallState
from src.schemas.call import AssistantConfig
from tests.handlers._factories import DrivenClock, make_assistant_config, make_call_handler, make_web_handler


class _Tape:
    def __init__(self, events: list[dict], drop_at_end: bool = False) -> None:
        self._raw = list(events)
        self.sent: list[dict] = []
        self.state = SimpleNamespace(name="OPEN")
        self.reply = None
        self._drop_at_end = drop_at_end

    async def send(self, message: dict) -> None:
        self.sent.append(message)

    async def append(self, pcm: bytes) -> None:
        self.sent.append({"type": "input_audio_buffer.append", "pcm": pcm})

    async def close(self) -> None:
        self.state.name = "CLOSED"

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        while self._raw:
            yield self._raw.pop(0)
        if self._drop_at_end:
            raise websockets.ConnectionClosedError(None, None)

    def truncates(self) -> list[dict]:
        return [m for m in self.sent if m.get("type") == "conversation.item.truncate"]


_PCM24 = base64.b64encode(b"\x00\x01" * 240).decode()
_EMPTY_RESPONSE = {"type": "response.done", "response": {"status": "completed", "output": []}}


def _replay_config() -> AssistantConfig:
    return make_assistant_config(
        name="Replay",
        system_prompt="Помогай по доступным фактам",
        raw_system_prompt="Помогай по доступным фактам",
    )


def _audio(item_id: str, delta: str) -> dict:
    return {"type": "response.output_audio.delta", "item_id": item_id, "delta": delta}


class _HangUpTape(_Tape):
    def __init__(self, events: list[dict], state: object) -> None:
        super().__init__(events)
        self._state = state

    async def _iter(self):
        async for raw in super()._iter():
            yield raw
        self._state.finalized = True


def _keep_session_open(h) -> AsyncMock:
    h._cp_on_receive_fatal = AsyncMock()
    return h._cp_on_receive_fatal


def _web_handler(realtime) -> WebCallHandler:
    h = make_web_handler(
        session_id="replay-web",
        state=WebCallState(session_id="replay-web"),
        assistant_config=_replay_config(),
        clock=DrivenClock(),
    )
    h.state.waiting_for_initial_greeting = False
    h.realtime = realtime
    h._control_task = None
    h._routed_this_utterance = False
    return h


def _telephony_handler() -> CallWebSocketHandler:
    h = make_call_handler(
        call_id="replay-tel",
        state=CallState(),
        assistant_config=_replay_config(),
        clock=DrivenClock(),
    )
    h.state.latest_media_timestamp = 1000
    h.realtime = CascadeProvider()
    h.recorder = None
    h.live_manager = None
    h._control_task = None
    h._routed_this_utterance = False
    h.websocket = AsyncMock()
    h.finalize_call_once = AsyncMock()
    return h


def _spoken(text: str) -> dict:
    return {
        "type": "response.done",
        "response": {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_audio", "transcript": text}]}],
        },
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
        return _web_handler(CascadeProvider()), _PCM24, _web_spoken
    return _telephony_handler(), _PCM24, _telephony_spoken


async def _lifecycle_event(leg, event):
    if event.get("type") == "response.created" and "origin" not in event["response"]:
        event = dict(
            event,
            response=dict(
                event["response"],
                origin={"generation": leg.h._cp_tool_generation(), "caller_turn": leg.h._cp_caller_turns},
            ),
        )
    await leg.h._cp_dispatch_provider_event(provider_event(event))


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
