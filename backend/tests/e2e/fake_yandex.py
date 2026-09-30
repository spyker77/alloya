import asyncio
import base64
import os
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np
import orjson
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, VOICE_BASE_HZ, speech_like_pcm

ECHO_WINDOW_S = 2.0
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
SYNTHETIC_TONES_HZ = (VOICE_BASE_HZ, INJECTED_VOICE_HZ, REPLY_VOICE_HZ)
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


class FaultEnum(StrEnum):
    SILENT = "silent"
    ACK_THEN_SILENT = "ack_then_silent"
    EMPTY_TEXT = "empty_text"
    WS_DROP = "ws_drop"
    NARRATED_SEARCH = "narrated_search"
    EMPTY_COMPLETION = "empty_completion"
    CANCELLED = "cancelled"


VALID_FAULTS = frozenset(fault.value for fault in FaultEnum)


class WordlessEnum(StrEnum):
    EMPTY = "empty"
    MISSING = "missing"
    REISSUE = "reissue"


VALID_WORDLESS = frozenset(outcome.value for outcome in WordlessEnum)


class NativeSearchEnum(StrEnum):
    EMPTY = "empty"
    NARRATED = "narrated"


VALID_NATIVE_SEARCH = frozenset(first_pass.value for first_pass in NativeSearchEnum)
NATIVE_LOOKUP_NARRATION_CHUNKS = ("Сейчас уточню ", "по базе ", "знаний.")
NATIVE_LOOKUP_NARRATION = "".join(NATIVE_LOOKUP_NARRATION_CHUNKS)
NATIVE_SEARCH_MS = 1550


@dataclass(frozen=True)
class NativeSearchPlan:
    first_pass: NativeSearchEnum
    search_ms: int
    narration_ms: int
    answer_ms: int


NARRATED_SEARCH_TEXT = '{"query": "балаяж цена"}'
CALLER_MUTING_FAULTS = frozenset({FaultEnum.EMPTY_TEXT, FaultEnum.WS_DROP})
CANCEL_DELAY_S = 0.5
CANCELLED_STATUS_DETAILS = {"type": "cancelled", "reason": "turn_detected", "error": None}
ASSISTANT_CONTENT_NOT_SUPPORTED = "Invalid client event: this assistant message content is not supported yet"
UNKNOWN_ITEM_ERROR = {
    "message": "Internal error.",
    "type": "server_error",
    "code": "internal_error",
    "event_id": None,
    "param": None,
}
DEFAULT_AUDIO_MS = 60
REPLY_FRAME_MS = 20
REPLY_FRAME_BYTES = PROVIDER_RATE * 2 * REPLY_FRAME_MS // 1000
IMPLICIT_COMMIT_MIN_MS = 100


@dataclass(frozen=True)
class SessionShape:
    fault: str = ""
    fault_count: int | None = None
    script: str = ""
    tool_calls: str = ""
    barge: bool = False
    audio_ms: int = DEFAULT_AUDIO_MS
    audible: bool = False
    transcribe_on_create: bool = True
    item_ids: bool = True
    cumulative: bool = True
    wordless: str = WordlessEnum.REISSUE.value
    implicit_commit: bool = True
    cancel_on_uncommitted_audio: bool = False
    stream_ms: int = 0
    native_search: str = ""
    search_ms: int = NATIVE_SEARCH_MS

    @classmethod
    def parse(cls, payload: dict) -> "SessionShape":
        unknown = set(payload) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown shape fields: {sorted(unknown)}")
        merged = {**asdict(cls()), **payload}
        if merged["fault_count"] is not None:
            merged["fault_count"] = int(merged["fault_count"])
        merged["audio_ms"] = int(merged["audio_ms"])
        merged["stream_ms"] = int(merged["stream_ms"])
        merged["search_ms"] = int(merged["search_ms"])
        for flag in (
            "barge",
            "audible",
            "transcribe_on_create",
            "item_ids",
            "cumulative",
            "implicit_commit",
            "cancel_on_uncommitted_audio",
        ):
            merged[flag] = bool(merged[flag])
        return cls(**merged).validated()

    def validated(self) -> "SessionShape":
        if self.fault and self.fault not in VALID_FAULTS:
            raise ValueError(f"unknown FAKE_YANDEX_FAULT {self.fault!r}; valid: {sorted(VALID_FAULTS)}")
        if self.fault_count is not None and self.fault_count < 1:
            raise ValueError(f"fault_count must be at least 1, got {self.fault_count}")
        if self.audio_ms < 1:
            raise ValueError(f"audio_ms must be positive, got {self.audio_ms}")
        if self.wordless not in VALID_WORDLESS:
            raise ValueError(f"unknown wordless outcome {self.wordless!r}; valid: {sorted(VALID_WORDLESS)}")
        if self.stream_ms < 0:
            raise ValueError(f"stream_ms must not be negative, got {self.stream_ms}")
        if self.native_search and self.native_search not in VALID_NATIVE_SEARCH:
            raise ValueError(f"unknown native_search {self.native_search!r}; valid: {sorted(VALID_NATIVE_SEARCH)}")
        if self.search_ms < 0:
            raise ValueError(f"search_ms must not be negative, got {self.search_ms}")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


BARGE_UTTERANCE = "подождите, я вас перебью"
DEFAULT_CALLER_SCRIPT = "переведите в техподдержку"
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
        self.host = host
        self.port = port
        self._voice_task = None
        self.tool_results: list[dict] = []
        self.session_instructions: list[str] = []
        self._resp_seq = 0
        self.saw_input_audio = False
        self.connections = 0
        self.unknown_item_deletes = 0
        self._items: set[str] = set()
        self._passes: dict[object, set[asyncio.Task]] = {}
        self._requesting: set[object] = set()
        self._configuration_generation = 0
        self._server: websockets.Server | None = None
        shape = SessionShape()
        overrides = {key: value for key, value in (("fault", fault), ("script", script)) if value}
        if overrides:
            shape = SessionShape.parse({**shape.as_dict(), **overrides})
        self.configure(shape, tool_calls)

    def configure(self, shape: SessionShape, tool_calls: list[ScriptedToolCall] | None = None) -> None:
        self._configuration_generation += 1
        self.shape = shape
        self.fault = shape.fault
        self.fault_count = shape.fault_count
        self.barge = shape.barge
        self.audio_ms = shape.audio_ms
        self.audible = shape.audible
        self.transcribe_on_create = shape.transcribe_on_create
        self.item_ids = shape.item_ids
        self.cumulative = shape.cumulative
        self.wordless = WordlessEnum(shape.wordless)
        self.implicit_commit = shape.implicit_commit
        self._audio_cancelled_requests: set[object] = set()
        self.stream_ms = shape.stream_ms
        self.native_search = NativeSearchEnum(shape.native_search) if shape.native_search else None
        self.search_ms = shape.search_ms
        self.narration_ms = shape.audio_ms
        self._pending_items: list[tuple[str, str, bool]] = []
        self._item_seq = 0
        self._heard = ""
        self._last_transcript = ""
        self._streaming_rid: str | None = None
        self._cancelled_rid: str | None = None
        self._continuing: dict[object, str] = {}
        self._stream_task: asyncio.Task | None = None
        self.scripts = NAMED_SCRIPTS.get(shape.script, [shape.script] if shape.script else [])
        self.tool_calls = tool_calls if tool_calls is not None else parse_tool_calls(shape.tool_calls)
        self.manual_turns = False
        self.file_search = False
        self._buffer_ms = 0.0
        self._buffer = bytearray()
        self._barged = False
        self._faulted = 0
        self._script_idx = 0
        self._reply_text = ""
        self._reply_audible_until = 0.0
        self._reply_audio = b""
        self._tool_idx = 0
        self.dropped_requests = 0
        self._chain_open = False
        self._chain_armed = False
        self._awaiting_tool_result = False
        self._answered = 0
        self.transcripts: list[dict] = []
        self.replies: list[dict] = []

    def _take_fault(self, fault: FaultEnum) -> bool:
        if self.fault != fault:
            return False
        if self.fault_count is not None and self._faulted >= self.fault_count:
            return False
        self._faulted += 1
        return True

    def status(self) -> dict:
        return {
            "shape": self.shape.as_dict(),
            "faulted": self._faulted,
            "answered": self._answered,
            "dropped_requests": self.dropped_requests,
            "connections": self.connections,
            "unknown_item_deletes": self.unknown_item_deletes,
            "transcripts": self.transcripts,
            "replies": self.replies,
        }

    async def start(self) -> None:
        self._server = await websockets.serve(self._handler, self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handler(self, ws) -> None:
        self.connections += 1
        self._items = set()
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
                        if "tools" in session:
                            self.file_search = any(
                                tool.get("name") == FILE_SEARCH_TOOL_NAME for tool in session["tools"] or []
                            )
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
                        if (
                            self.shape.cancel_on_uncommitted_audio
                            and self.manual_turns
                            and self._buffer_ms >= IMPLICIT_COMMIT_MIN_MS
                        ):
                            if ws in self._requesting:
                                self._audio_cancelled_requests.add(ws)
                            await self._cancel_streaming_reply()
                    case "input_audio_buffer.commit" if self.manual_turns:
                        await self._cancel_streaming_reply()
                        await self._transcribe_committed_turn(ws)
                    case "conversation.item.create":
                        await self._accept_conversation_item(ws, msg.get("item") or {})
                    case "conversation.item.delete":
                        await self._delete_item(ws, msg.get("item_id") or "")
                    case "response.create" if ws in self._continuing or ws in self._requesting:
                        self._drop_request(ws)
                    case "response.create":
                        await self._cancel_streaming_reply()
                        if (
                            self.shape.cancel_on_uncommitted_audio
                            and self.manual_turns
                            and self._buffer_ms >= IMPLICIT_COMMIT_MIN_MS
                        ):
                            self._audio_cancelled_requests.add(ws)
                        self._requesting.add(ws)
                        self._start_pass(ws, self._requested_reply(ws))
        except websockets.ConnectionClosed:
            pass
        finally:
            self._continuing.pop(ws, None)
            self._requesting.discard(ws)
            self._audio_cancelled_requests.discard(ws)
            for task in self._passes.pop(ws, set()):
                task.cancel()

    async def _requested_reply(self, ws) -> None:
        try:
            if (
                self.implicit_commit
                and self.manual_turns
                and not self._pending_items
                and self._buffer_ms >= IMPLICIT_COMMIT_MIN_MS
            ):
                self._commit_implicitly()
            await self._transcribe_pending_items(ws)
            answering_caller = self.manual_turns and self._script_idx > 0
            await self._respond(ws, answering_caller)
        except websockets.ConnectionClosed:
            return
        finally:
            self._requesting.discard(ws)
            self._audio_cancelled_requests.discard(ws)
        self._voice_task = asyncio.ensure_future(self._maybe_voice_caller(ws))

    async def _delete_item(self, ws, item_id: str) -> None:
        if item_id not in self._items:
            self.unknown_item_deletes += 1
            await _send(ws, {"type": "error", "error": dict(UNKNOWN_ITEM_ERROR)})
            return
        self._items.discard(item_id)
        await _send(ws, {"type": "conversation.item.deleted", "item_id": item_id})

    async def _accept_conversation_item(self, ws, item: dict) -> None:
        content_type = (item.get("content") or [{}])[0].get("type")
        if item.get("role") == "assistant" and content_type == "text":
            await ws.close()
            return
        if item.get("role") == "assistant" and content_type != "input_text":
            await _send(ws, {"type": "error", "error": {"message": ASSISTANT_CONTENT_NOT_SUPPORTED}})
            return
        if item.get("id"):
            self._items.add(item["id"])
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

    async def _cancel_streaming_reply(self) -> None:
        task = self._stream_task
        if task is None or task.done() or self._streaming_rid is None:
            return
        self._cancelled_rid = self._streaming_rid
        await task

    async def _transcribe_pending_items(self, ws) -> None:
        if not self._pending_items:
            return
        item = self._pending_items[-1][0]
        words = " ".join(words for _, words, _ in self._pending_items if words)
        caller = any(caller for _, _, caller in self._pending_items)
        self._pending_items.clear()
        await self._transcribe(ws, words, caller, item)

    def _commit_implicitly(self) -> None:
        self._buffer_ms = 0.0
        self._buffer.clear()
        self._item_seq += 1
        self._pending_items.append((f"item_heard_{self._item_seq}", "", False))

    async def _transcribe_committed_turn(self, ws) -> None:
        committed = bytes(self._buffer)
        self._buffer_ms = 0.0
        self._buffer.clear()
        own_words = self._own_words_heard()
        self._item_seq += 1
        item = f"item_heard_{self._item_seq}"
        if not caller_speech_present(committed):
            words, caller = own_words, False
        elif self._script_idx >= len(self.scripts):
            return
        else:
            words, caller = self.scripts[self._script_idx], True
            self._script_idx += 1
        if self.transcribe_on_create:
            self._pending_items.append((item, words, caller))
            return
        await self._transcribe(ws, words, caller, item)

    async def _transcribe(self, ws, words: str, caller: bool, item: str | None = None) -> None:
        if words:
            self._heard = f"{self._heard} {words}".strip()
            text = self._heard if self.cumulative else words
        else:
            match self.wordless:
                case WordlessEnum.MISSING:
                    return
                case WordlessEnum.EMPTY:
                    text = ""
                case WordlessEnum.REISSUE:
                    text = self._last_transcript
        self._last_transcript = text
        self.transcripts.append({"at": time.monotonic(), "text": text, "caller": caller, "item_id": item})
        event = {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}
        if self.item_ids and item is not None:
            event |= {"item_id": item, "content_index": 0}
        await _send(ws, event)

    async def _maybe_voice_caller(self, ws) -> None:
        if self._awaiting_tool_result or self._script_idx >= len(self.scripts) or self.fault in CALLER_MUTING_FAULTS:
            return
        generation = self._configuration_generation
        await asyncio.sleep(0.2)
        if (
            generation != self._configuration_generation
            or self.manual_turns
            or self._awaiting_tool_result
            or self._script_idx >= len(self.scripts)
            or self.fault in CALLER_MUTING_FAULTS
        ):
            return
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
        self._buffer_ms = 0.0
        self._item_seq += 1
        await self._transcribe(ws, utterance, True, f"item_heard_{self._item_seq}")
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
        if self._take_fault(FaultEnum.SILENT):
            return
        if self._take_fault(FaultEnum.ACK_THEN_SILENT):
            self._resp_seq += 1
            await _send(ws, {"type": "response.created", "response": {"id": f"resp_{self._resp_seq}"}})
            return
        self._resp_seq += 1
        rid, item = f"resp_{self._resp_seq}", f"item_{self._resp_seq}"
        if self._take_fault(FaultEnum.EMPTY_TEXT):
            await _send(ws, {"type": "error", "error": {"code": "INVALID_ARGUMENT", "message": "Empty text"}})
            return
        if self._take_fault(FaultEnum.WS_DROP):
            delta = base64.b64encode(b"\x00" * 960).decode()
            await _send(
                ws, {"type": "response.output_audio.delta", "delta": delta, "item_id": item, "response_id": rid}
            )
            await ws.close()
            return
        await _send(ws, {"type": "response.created", "response": {"id": rid, "status": "in_progress", "output": []}})
        if ws in self._audio_cancelled_requests:
            await _send_cancelled(ws, rid)
            return
        if answering_caller and self._take_fault(FaultEnum.EMPTY_COMPLETION):
            await _send(
                ws,
                {
                    "type": "response.done",
                    "response": {"id": rid, "status": "completed", "output": [], "usage": {}},
                },
            )
            return
        if answering_caller and self._take_fault(FaultEnum.CANCELLED):
            await asyncio.sleep(CANCEL_DELAY_S)
            await _send_cancelled(ws, rid)
            return
        if answering_caller and self._take_fault(FaultEnum.NARRATED_SEARCH):
            await self._narrate_search(ws, rid, item)
            return
        scripted = self._next_tool_call(answering_caller)
        if scripted is not None:
            self._awaiting_tool_result = True
            await self._respond_with_tool_call(ws, rid, scripted)
            return
        if answering_caller and self.native_search is not None and self.file_search and self.manual_turns:
            plan = NativeSearchPlan(self.native_search, self.search_ms, self.narration_ms, self.audio_ms)
            self._streaming_rid = rid
            self._start_pass(ws, self._search_natively(ws, rid, item, plan))
            return
        chunks = self._answer_chunks() if answering_caller else GREETING_CHUNKS
        await self._speak(ws, rid, item, chunks, self.audio_ms, answering_caller)

    async def _speak(
        self,
        ws,
        rid: str,
        item: str,
        chunks: tuple[str, ...],
        audio_ms: int,
        answering_caller: bool,
    ) -> None:
        self._reply_text = "".join(chunks)
        reply = {
            "response_id": rid,
            "input_item_id": self.transcripts[-1]["item_id"] if answering_caller and self.transcripts else None,
            "text": self._reply_text,
            "completed": False,
        }
        self.replies.append(reply)
        self._reply_audible_until = time.monotonic() + audio_ms / 1000
        self._streaming_rid = rid
        for chunk in chunks:
            await _send(ws, {"type": "response.output_text.delta", "delta": chunk, "item_id": item, "response_id": rid})
        for i in range(max(1, audio_ms // REPLY_FRAME_MS)):
            if self._cancelled_rid == rid:
                self._stop_streaming(rid)
                await _send_cancelled(ws, rid)
                return
            if self.stream_ms:
                await asyncio.sleep(self.stream_ms / 1000)
            await _send(
                ws,
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(self._reply_frame(i, audio_ms)).decode(),
                    "item_id": item,
                    "response_id": rid,
                },
            )
            if i < DEFAULT_AUDIO_MS // REPLY_FRAME_MS:
                await asyncio.sleep(REPLY_FRAME_MS / 1000)
            if self.barge and answering_caller and i == 0 and not self._barged:
                self._barged = True
                await _send(ws, {"type": "input_audio_buffer.speech_started", "audio_start_ms": 0})
                await asyncio.sleep(0.05)
                await _send(ws, {"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 0})
                self._item_seq += 1
                await self._transcribe(ws, BARGE_UTTERANCE, True, f"item_heard_{self._item_seq}")
        self._stop_streaming(rid)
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
        reply["completed"] = True

    def _stop_streaming(self, rid: str) -> None:
        if self._streaming_rid == rid:
            self._streaming_rid = None

    def _start_pass(self, ws, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._passes.setdefault(ws, set()).add(task)
        self._stream_task = task

    async def _search_natively(self, ws, rid: str, item: str, plan: NativeSearchPlan) -> None:
        try:
            if plan.first_pass is NativeSearchEnum.NARRATED:
                await self._speak(ws, rid, item, NATIVE_LOOKUP_NARRATION_CHUNKS, plan.narration_ms, True)
            elif not await self._search_silently(ws, rid, plan.search_ms):
                return
        except websockets.ConnectionClosed:
            return
        self._resp_seq += 1
        answer_rid, answer_item = f"resp_{self._resp_seq}", f"item_{self._resp_seq}"
        self._streaming_rid = answer_rid
        self._continuing[ws] = answer_rid
        self._start_pass(ws, self._answer_unrequested(ws, answer_rid, answer_item, plan.answer_ms))

    async def _search_silently(self, ws, rid: str, search_ms: int) -> bool:
        for _ in range(round(search_ms / REPLY_FRAME_MS)):
            if self._cancelled_rid == rid:
                break
            await asyncio.sleep(REPLY_FRAME_MS / 1000)
        self._stop_streaming(rid)
        if self._cancelled_rid == rid:
            await _send_cancelled(ws, rid)
            return False
        await _send(
            ws, {"type": "response.done", "response": {"id": rid, "status": "completed", "output": [], "usage": {}}}
        )
        return True

    async def _answer_unrequested(self, ws, rid: str, item: str, answer_ms: int) -> None:
        try:
            if self._cancelled_rid == rid:
                self._stop_streaming(rid)
                return
            await _send(
                ws, {"type": "response.created", "response": {"id": rid, "status": "in_progress", "output": []}}
            )
            await self._speak(ws, rid, item, self._answer_chunks(), answer_ms, True)
        except websockets.ConnectionClosed:
            return
        finally:
            self._release_continuation(ws, rid)

    def _drop_request(self, ws) -> None:
        self.dropped_requests += 1

    def _release_continuation(self, ws, rid: str) -> None:
        if self._continuing.get(ws) == rid:
            del self._continuing[ws]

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

    def _reply_frame(self, index: int, audio_ms: int) -> bytes:
        if not self.audible:
            return b"\x00" * REPLY_FRAME_BYTES
        if index == 0:
            self._reply_audio = speech_like_pcm(max(REPLY_FRAME_MS, audio_ms), PROVIDER_RATE, REPLY_VOICE_HZ)
        start = index * REPLY_FRAME_BYTES
        return self._reply_audio[start : start + REPLY_FRAME_BYTES].ljust(REPLY_FRAME_BYTES, b"\x00")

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


async def _send_cancelled(ws, rid: str) -> None:
    await _send(
        ws,
        {
            "type": "response.done",
            "response": {
                "id": rid,
                "status": "cancelled",
                "status_details": dict(CANCELLED_STATUS_DETAILS),
                "output": [],
                "usage": {},
            },
        },
    )


INTROSPECTION_PORT = 9102
INSTRUCTIONS_PATH = "/instructions"
SHAPE_PATH = "/shape"


def build_introspection_app(fake: "FakeYandexRealtime") -> Starlette:
    async def instructions(request):
        return JSONResponse({"instructions": fake.session_instructions})

    async def shape(request):
        if request.method == "POST":
            try:
                fake.configure(SessionShape.parse(await request.json()))
            except (ValueError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(fake.status())

    return Starlette(
        routes=[
            Route(INSTRUCTIONS_PATH, instructions, methods=["GET"]),
            Route(SHAPE_PATH, shape, methods=["GET", "POST"]),
        ]
    )


if __name__ == "__main__":
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9101
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    fake = FakeYandexRealtime(host=host, port=port)

    async def _run() -> None:
        await fake.start()
        print(f"fake Yandex realtime on ws://{host}:{port}", flush=True)
        introspection = uvicorn.Server(
            uvicorn.Config(build_introspection_app(fake), host=host, port=INTROSPECTION_PORT, log_level="warning")
        )
        await introspection.serve()

    asyncio.run(_run())
