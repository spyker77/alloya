import asyncio
import base64
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import orjson
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from tests.e2e.audio import speech_like_pcm

from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

ECHO_WINDOW_S = 2.0
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
SYNTHETIC_TONES_HZ = (120.0, 700.0)
TONE_HALF_WIDTH_HZ = 25.0
CALLER_RMS_FLOOR = 300.0
BUFFER_CAP_BYTES = 24000 * 2 * 30
PROVIDER_RATE = 24000


def caller_speech_present(pcm: bytes) -> bool:
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float64)
    if len(samples) < PROVIDER_RATE // 10:
        return False
    spectrum = np.abs(np.fft.rfft(samples)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1 / PROVIDER_RATE)
    voice_band = (freqs >= 80) & (freqs <= 3600)
    synthetic = np.zeros_like(freqs, dtype=bool)
    for tone in SYNTHETIC_TONES_HZ:
        synthetic |= np.abs(freqs - tone) <= TONE_HALF_WIDTH_HZ
    residual_energy = spectrum[voice_band & ~synthetic].sum() / len(samples)
    residual_rms = np.sqrt(residual_energy / len(samples) * 2) if residual_energy > 0 else 0.0
    return bool(residual_rms > CALLER_RMS_FLOOR)


def spoken_clip_at(now: float, ledger_path: str = SPOKEN_LEDGER) -> str:
    if not ledger_path or not Path(ledger_path).exists():
        return ""
    with Path(ledger_path).open(encoding="utf-8") as f:
        for line in reversed(f.readlines()):
            entry = orjson.loads(line)
            if entry.get("voiced") and entry["at"] <= now <= entry["at"] + entry["seconds"] + ECHO_WINDOW_S:
                return entry["text"]
    return ""


GREETING_CHUNKS = ("Здравствуйте! ", "Чем могу ", "помочь?")
GREETING = "".join(GREETING_CHUNKS)
ANSWER_CHUNKS = ("Секундочку, ", "сейчас ", "помогу.")
ANSWER = "".join(ANSWER_CHUNKS)
FOLLOWUP_ANSWER_CHUNKS = (
    ("Готово, ", "записал ", "заказ."),
    ("Принял, ", "оформляю ", "сейчас."),
    ("Хорошо, ", "добавил ", "в список."),
    ("Уточню ", "детали ", "и вернусь."),
    ("Записал, ", "спасибо ", "большое."),
    ("Понял ", "вас, ", "выполняю."),
    ("Отметил, ", "всё ", "верно."),
)
VALID_FAULTS = frozenset({"empty_text", "ws_drop", "silent", "ack_then_silent", "narrated_search"})
NARRATED_SEARCH_TEXT = '{"query": "балаяж цена"}'
CALLER_MUTING_FAULTS = frozenset({"empty_text", "ws_drop"})
BARGE_UTTERANCE = "подождите, я вас перебью"
DEFAULT_CALLER_SCRIPT = "переведите меня на техподдержку, приложение выдаёт ошибку при входе"
WAITING_FOLLOWUP = "спасибо, я на линии, жду специалиста"
ORDER_TURNS = [
    "здравствуйте, хочу оформить заказ",
    "да, всё верно, оформляйте",
    "и ещё один заказ, пожалуйста",
    "да, я подтверждаю",
    "запишите, пожалуйста, ещё раз",
    "повторите заказ, пожалуйста",
    "и последний заказ",
    "хорошо, спасибо",
]
NAMED_SCRIPTS = {
    "1": [DEFAULT_CALLER_SCRIPT],
    "wordless": [DEFAULT_CALLER_SCRIPT, "", "", "", ""],
    "waiting": [DEFAULT_CALLER_SCRIPT, WAITING_FOLLOWUP],
    "orders": ORDER_TURNS,
    "echo": [ORDER_TURNS[0], IDLE_REENGAGE_LINE],
}


@dataclass(frozen=True)
class ScriptedToolCall:
    name: str
    arguments: dict
    chain: bool = False


def parse_tool_calls(raw: str) -> list[ScriptedToolCall]:
    if not raw:
        return []
    try:
        entries = orjson.loads(raw)
    except orjson.JSONDecodeError as e:
        raise ValueError(f"FAKE_YANDEX_TOOL_CALLS is not JSON: {e}") from e
    if not isinstance(entries, list):
        raise ValueError(f"FAKE_YANDEX_TOOL_CALLS must be a JSON array, got {type(entries).__name__}")
    return [_scripted_tool_call(entry) for entry in entries]


def _scripted_tool_call(entry) -> ScriptedToolCall:
    if not isinstance(entry, dict):
        raise ValueError(f"scripted tool call must be an object, got {entry!r}")
    name = entry.get("name")
    if not name:
        raise ValueError(f"scripted tool call needs a name: {entry!r}")
    arguments = entry.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ValueError(f"scripted tool call arguments must be an object: {entry!r}")
    chain = entry.get("chain", False)
    if not isinstance(chain, bool):
        raise ValueError(f"scripted tool call chain must be a boolean: {entry!r}")
    return ScriptedToolCall(name, arguments, chain)


class FakeYandexRealtime:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9101,
        fault: str = "",
        script: str = "",
        tool_calls: list[ScriptedToolCall] | None = None,
    ) -> None:
        self._buffer_ms = 0.0  # audio received since the last commit, in ms — mirrors the provider
        self._buffer = bytearray()
        self.host = host
        self.port = port
        self.fault = fault or os.environ.get("FAKE_YANDEX_FAULT", "")
        self.barge = os.environ.get("FAKE_YANDEX_BARGE", "") == "1"
        self.audio_ms = int(os.environ.get("FAKE_YANDEX_AUDIO_MS", "") or 60)
        self.audible = os.environ.get("FAKE_YANDEX_AUDIO", "silence") == "speech"
        self._barged = False
        self.manual_turns = False
        self._voice_task = None
        if self.fault and self.fault not in VALID_FAULTS:
            raise ValueError(f"unknown FAKE_YANDEX_FAULT {self.fault!r}; valid: {sorted(VALID_FAULTS)}")
        raw_script = script or os.environ.get("FAKE_YANDEX_SCRIPT", "")
        self.scripts = NAMED_SCRIPTS.get(raw_script, [raw_script] if raw_script else [])
        self._script_idx = 0
        self._reply_text = ""
        self._reply_audible_until = 0.0
        self._reply_audio = b""
        if tool_calls is None:
            tool_calls = parse_tool_calls(os.environ.get("FAKE_YANDEX_TOOL_CALLS", ""))
        self.tool_calls = tool_calls
        self._tool_idx = 0
        self._chain_open = False  # a tool result came back for a call marked chain → the next call may fire
        self._chain_armed = False
        self._awaiting_tool_result = False  # a real caller does not speak into an open tool call
        self.tool_results: list[dict] = []
        self._answered = 0
        self.session_instructions: list[str] = []
        self._resp_seq = 0  # unique ids per response so multi-turn turn-tracking doesn't collide
        self.saw_input_audio = False
        self.connections = 0
        self._server: websockets.Server | None = None

    async def start(self) -> None:
        self._server = await websockets.serve(self._handler, self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handler(self, ws) -> None:
        self.connections += 1
        await _send(ws, {"type": "session.created", "session": {"id": "fake", "object": "realtime.session"}})
        try:
            async for raw in ws:
                try:
                    msg = orjson.loads(raw)
                except orjson.JSONDecodeError:
                    continue
                match msg.get("type"):
                    case "session.update":
                        session = msg.get("session", {})
                        audio_in = (session.get("audio") or {}).get("input") or {}
                        instructions = session.get("instructions")
                        if instructions:
                            self.session_instructions.append(instructions)
                        if "turn_detection" in audio_in:
                            was_manual = self.manual_turns
                            self.manual_turns = audio_in.get("turn_detection") is None
                            if was_manual and not self.manual_turns:
                                self._voice_task = asyncio.ensure_future(self._maybe_voice_caller(ws))
                        await _send(ws, {"type": "session.updated", "session": session})
                    case "input_audio_buffer.append":
                        self.saw_input_audio = True
                        pcm = base64.b64decode(msg.get("audio") or "")
                        self._buffer_ms += len(pcm) / 2 / 24000 * 1000
                        self._buffer += pcm
                        del self._buffer[:-BUFFER_CAP_BYTES]
                    case "input_audio_buffer.commit" if self.manual_turns:
                        await self._transcribe_committed_turn(ws)
                    case "conversation.item.create":
                        await self._accept_conversation_item(ws, msg.get("item") or {})
                    case "response.create":
                        await self._respond(ws, self.manual_turns and self._script_idx > 0)
                        await self._maybe_voice_caller(ws)
        except websockets.ConnectionClosed:
            pass

    async def _accept_conversation_item(self, ws, item: dict) -> None:
        if item.get("type") == "function_call_output":
            self.tool_results.append(item)
            self._awaiting_tool_result = False
            self._chain_open = self._chain_armed
            self._chain_armed = False
        await _send(ws, {"type": "conversation.item.created", "item": item})

    def _own_words_heard(self) -> str:
        if self.audible and self._reply_text and time.monotonic() <= self._reply_audible_until + ECHO_WINDOW_S:
            return self._reply_text
        return spoken_clip_at(time.time())

    async def _transcribe_committed_turn(self, ws) -> None:
        committed = bytes(self._buffer)
        self._buffer_ms = 0.0
        self._buffer.clear()
        own_words = self._own_words_heard()
        if own_words and not caller_speech_present(committed):
            await _send(ws, {"type": "conversation.item.input_audio_transcription.completed", "transcript": own_words})
            return
        if self._script_idx >= len(self.scripts):
            return
        utterance = self.scripts[self._script_idx]
        self._script_idx += 1
        await _send(ws, {"type": "conversation.item.input_audio_transcription.completed", "transcript": utterance})

    async def _maybe_voice_caller(self, ws) -> None:
        if self._awaiting_tool_result or self._script_idx >= len(self.scripts) or self.fault in CALLER_MUTING_FAULTS:
            return
        await asyncio.sleep(0.2)  # let the app commit the greeting turn before the caller "speaks"
        if self.manual_turns:
            return  # the app owns the turns now: the caller "speaks" only through its commits
        utterance = self.scripts[self._script_idx]
        self._script_idx += 1
        await _send(ws, {"type": "input_audio_buffer.speech_started", "audio_start_ms": 0})
        await _send(
            ws,
            {
                "type": "input_audio_buffer.speech_stopped",
                "audio_end_ms": max(0.0, self._buffer_ms - CALL_VAD_SILENCE_MS),
            },
        )
        self._buffer_ms = 0.0  # the provider commits here and its counter restarts
        await _send(ws, {"type": "conversation.item.input_audio_transcription.completed", "transcript": utterance})
        await self._respond(ws, True)

    def _next_tool_call(self, answering_caller: bool) -> ScriptedToolCall | None:
        if self._tool_idx >= len(self.tool_calls):
            return None
        if not answering_caller and not self._chain_open:
            return None
        scripted = self.tool_calls[self._tool_idx]
        self._tool_idx += 1
        self._chain_open = False
        self._chain_armed = scripted.chain
        return scripted

    async def _respond(self, ws, answering_caller: bool) -> None:
        if self.fault == "silent":
            return  # accepted the response.create and produced nothing — the caller hears dead air
        if self.fault == "ack_then_silent":
            self._resp_seq += 1
            await _send(ws, {"type": "response.created", "response": {"id": f"resp_{self._resp_seq}"}})
            return
        self._resp_seq += 1
        rid, item = f"resp_{self._resp_seq}", f"item_{self._resp_seq}"
        if self.fault == "empty_text":
            await _send(ws, {"type": "error", "error": {"code": "INVALID_ARGUMENT", "message": "Empty text"}})
            return
        if self.fault == "ws_drop":
            delta = base64.b64encode(b"\x00" * 960).decode()
            await _send(
                ws, {"type": "response.output_audio.delta", "delta": delta, "item_id": item, "response_id": rid}
            )
            await ws.close()  # drop mid-response
            return
        await _send(ws, {"type": "response.created", "response": {"id": rid, "status": "in_progress", "output": []}})
        if self.fault == "narrated_search" and answering_caller:
            await self._narrate_search(ws, rid, item)
            return
        scripted = self._next_tool_call(answering_caller)
        if scripted is not None:
            self._awaiting_tool_result = True
            await self._respond_with_tool_call(ws, rid, scripted)
            return
        chunks = self._answer_chunks() if answering_caller else GREETING_CHUNKS
        self._reply_text = "".join(chunks)
        self._reply_audible_until = time.monotonic() + self.audio_ms / 1000
        for chunk in chunks:
            await _send(ws, {"type": "response.output_text.delta", "delta": chunk, "item_id": item, "response_id": rid})
        for i in range(max(1, self.audio_ms // 20)):  # 960 B of PCM16 @ 24 kHz == 20 ms
            await _send(
                ws,
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(self._reply_frame(i)).decode(),
                    "item_id": item,
                    "response_id": rid,
                },
            )
            if i < 3:
                await asyncio.sleep(0.02)  # keep the default 60 ms timeline byte-identical
            if self.barge and answering_caller and i == 0 and not self._barged:
                self._barged = True
                await _send(ws, {"type": "input_audio_buffer.speech_started", "audio_start_ms": 0})
                await asyncio.sleep(0.05)
                await _send(ws, {"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 0})
                await _send(
                    ws,
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "transcript": BARGE_UTTERANCE,
                    },
                )
        await _send(ws, {"type": "response.output_audio.done", "item_id": item, "response_id": rid})
        await _send(
            ws,
            {
                "type": "response.done",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_audio", "transcript": "".join(chunks)}],
                        }
                    ],
                    "usage": {},
                },
            },
        )

    async def _narrate_search(self, ws, rid: str, item: str) -> None:
        await _send(
            ws,
            {"type": "response.output_text.delta", "delta": NARRATED_SEARCH_TEXT, "item_id": item, "response_id": rid},
        )
        await _send(
            ws,
            {
                "type": "response.done",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": NARRATED_SEARCH_TEXT}],
                        }
                    ],
                    "usage": {},
                },
            },
        )

    def _reply_frame(self, index: int) -> bytes:
        if not self.audible:
            return b"\x00" * 960
        if index == 0:
            self._reply_audio = speech_like_pcm(max(20, self.audio_ms), 24000)
        return self._reply_audio[index * 960 : (index + 1) * 960].ljust(960, b"\x00")

    def _answer_chunks(self) -> tuple[str, ...]:
        answered = self._answered
        self._answered += 1
        if answered == 0:
            return ANSWER_CHUNKS
        return FOLLOWUP_ANSWER_CHUNKS[(answered - 1) % len(FOLLOWUP_ANSWER_CHUNKS)]

    async def _respond_with_tool_call(self, ws, rid: str, scripted: ScriptedToolCall) -> None:
        call_id = f"call_{self._resp_seq}"
        await _send(
            ws,
            {
                "type": "response.done",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "output": [
                        {
                            "type": "function_call",
                            "name": scripted.name,
                            "arguments": orjson.dumps(scripted.arguments).decode(),
                            "call_id": call_id,
                            "content": None,
                        }
                    ],
                    "usage": {},
                },
            },
        )


async def _send(ws, obj: dict) -> None:
    await ws.send(orjson.dumps(obj).decode())


INTROSPECTION_PORT = 9102  # plain HTTP: what a test reads to see what REALLY reached the provider
INSTRUCTIONS_PATH = "/instructions"


def build_introspection_app(fake: "FakeYandexRealtime") -> Starlette:
    async def instructions(request):
        return JSONResponse({"instructions": fake.session_instructions})

    return Starlette(routes=[Route(INSTRUCTIONS_PATH, instructions, methods=["GET"])])


if __name__ == "__main__":
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9101
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"  # as a compose service, must be reachable off-loopback
    fake = FakeYandexRealtime(host=host, port=port)

    async def _run() -> None:
        await fake.start()
        print(f"fake Yandex realtime on ws://{host}:{port}", flush=True)
        introspection = uvicorn.Server(
            uvicorn.Config(build_introspection_app(fake), host=host, port=INTROSPECTION_PORT, log_level="warning")
        )
        await introspection.serve()

    asyncio.run(_run())
