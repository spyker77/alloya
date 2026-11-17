import asyncio
import base64
import json
import math
import os
import re
import sys
import time
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from itertools import chain
from pathlib import Path

import httpx2
import numpy as np
import websockets
from dotenv import dotenv_values

from src.ai.models import PER_M, Unit
from src.config import CONFIG
from src.handlers.call_helpers.pcm_audio import pcm16_rms, resample_pcm16

from ._caller_stream import (
    FRAME_BYTES,
    FRAME_MS,
    LIVE_WS_URL,
    MAX_CALLER_DELEGATIONS,
    PCM_RATE,
    AudioBuffer,
    CallerCoach,
    CallerModel,
    StreamingPhoneAudio,
    live_caller_cost,
    live_coach_cost,
    live_session_start,
    live_transcript_events,
    record_pcm,
)
from ._conversation_spec import ConvResult, server_turns_before_end
from ._helper import API_BASE_URL, AuthHeaders
from ._provider_socket import BROWSER_AUDIO_FORMAT, build_openai_session_update, openai_connection_params
from ._web_call import WebCall, audio_frame, bearer_token, fold_transcript_events, web_call
from .smart_turn._audio import add_noise, degrade_via_8k, ffmpeg, s16


@dataclass
class TokenUsage:
    input_text: int = 0
    input_audio: int = 0
    cached_input_text: int = 0
    cached_input_audio: int = 0
    output_text: int = 0
    output_audio: int = 0
    input_audio_seconds: float = 0.0
    output_audio_seconds: float = 0.0

    def add_input_audio(self, num_bytes: int, sample_rate: int) -> None:
        self.input_audio_seconds += num_bytes / (sample_rate * 2)

    def add_output_audio(self, num_bytes: int, sample_rate: int) -> None:
        self.output_audio_seconds += num_bytes / (sample_rate * 2)

    def update_from_openai(self, usage: dict, cached_inclusive: bool = True) -> None:
        if not usage:
            return
        input_details = usage.get("input_token_details") or {}
        output_details = usage.get("output_token_details") or {}
        cached_details = input_details.get("cached_tokens_details") or {}

        text = int(input_details.get("text_tokens") or 0)
        audio = int(input_details.get("audio_tokens") or 0)
        cached_text = int(cached_details.get("text_tokens") or 0)
        cached_audio = int(cached_details.get("audio_tokens") or 0)
        if not cached_inclusive:
            text += cached_text
            audio += cached_audio

        self.input_text += text
        self.input_audio += audio
        self.cached_input_text += cached_text
        self.cached_input_audio += cached_audio
        self.output_text += int(output_details.get("text_tokens") or 0)
        self.output_audio += int(output_details.get("audio_tokens") or 0)

    def to_units(self) -> dict[Unit, float]:
        return {
            Unit.INPUT_TEXT_TOKEN: max(0, self.input_text - self.cached_input_text),
            Unit.CACHED_INPUT_TEXT_TOKEN: self.cached_input_text,
            Unit.OUTPUT_TEXT_TOKEN: self.output_text,
            Unit.INPUT_AUDIO_TOKEN: max(0, self.input_audio - self.cached_input_audio),
            Unit.CACHED_INPUT_AUDIO_TOKEN: self.cached_input_audio,
            Unit.OUTPUT_AUDIO_TOKEN: self.output_audio,
            Unit.INPUT_AUDIO_SECOND: round(self.input_audio_seconds, 2),
            Unit.OUTPUT_AUDIO_SECOND: round(self.output_audio_seconds, 2),
        }


CALLER_VOICE = "cedar"
TRAILING_SILENCE_S = 1.2
GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
QUIET_S = 1.5
VAD_SETTLE_S = 1.0
FREE_WALL_CLOCK_S = 180.0
BRIDGE_WALL_CLOCK_S = 240.0
LIVE_START_TIMEOUT = 15.0
LIVE_CLOSE_TIMEOUT = 15.0
ELEVEN_API_URL = "https://api.elevenlabs.io/v1"
ELEVEN_WS_URL = "wss://api.elevenlabs.io/v1/convai/realtime"
ELEVEN_VOICE = "brian"
ELEVEN_COST_ATTEMPTS = 3
GEMINI_CALLER_MODEL = "gemini-3.8-live"
GEMINI_WS_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
GEMINI_IN_RATE = 16000
GEMINI_SETUP_TIMEOUT = 15.0
CLIP_GAP_S = 1.0
AUDIBLE_RMS = 100
PHONE_NOISE_SEED = 1234
END_SETTLEMENT_TIMEOUT_S = 15.0
REALTIME_CALLER_RATES: dict[Unit, float] = {
    Unit.INPUT_TEXT_TOKEN: 4.0 / PER_M,
    Unit.CACHED_INPUT_TEXT_TOKEN: 0.40 / PER_M,
    Unit.OUTPUT_TEXT_TOKEN: 24.0 / PER_M,
    Unit.INPUT_AUDIO_TOKEN: 32.0 / PER_M,
    Unit.CACHED_INPUT_AUDIO_TOKEN: 0.40 / PER_M,
    Unit.OUTPUT_AUDIO_TOKEN: 64.0 / PER_M,
}
HANG_UP_TOOL = {
    "type": "function",
    "name": "hang_up",
    "description": "Вызови, когда разговор завершён: ты попрощался и цель звонка достигнута.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}
MAX_HANG_UP_DECLINES = 1
HANG_UP_FLUSH_S = 15.0
HANG_UP_DECLINED = (
    "Трубка НЕ положена: ассистент задал вопрос и ждёт ответа. Ответь ему по своему заданию и только потом прощайся."
)
NO_REGREET = "Ассистент уже поздоровался первым — НЕ здоровайся в ответ, сразу переходи к делу. "
DIRECTOR_PREAMBLE = (
    "Ты — клиент, звонишь в организацию по телефону. Говори по-русски, естественно и коротко, по одной реплике. "
    f"{NO_REGREET}"
    "Инструкции в квадратных скобках вида [ЗАДАНИЕ:…] — это подсказки режиссёра: выполни их живой речью, но НИКОГДА "
    "не зачитывай их вслух и не упоминай. Если сказано «произнеси дословно…» — повтори строку слово в слово. Не "
    "выдумывай факты об организации. Не завершай соединение самостоятельно: порядок реплик задаёт режиссёр."
)
FREE_BASE = (
    "Ты — клиент, звонишь в организацию по телефону. Говори по-русски, естественно и коротко, по одной реплике за раз, "
    f"как в живом разговоре. {NO_REGREET}Не выдумывай факты об организации. "
    "Задание описывает твоё поведение, а не текст для озвучивания. Произноси только реплики, обращённые к собеседнику; "
    "не читай инструкции, ремарки и обозначения пауз. Если нужно ждать, не выдавай аудиоответ. "
    "Ожидание не отменяет ответы, уточнения и перебивания, предусмотренные твоим заданием. "
)
FREE_PREAMBLE = f"{FREE_BASE}Достигнув своей цели — попрощайся и вызови hang_up."
FREE_PREAMBLE_NO_HANGUP = (
    f"{FREE_BASE}Достигнув своей цели — попрощайся. "
    "После прощания МОЛЧИ и жди — завершить разговор должен ассистент, не ты."
)
LIVE_BEGIN = "Начни разговор по своему заданию. Если собеседник уже говорит, дождись конца приветствия."


@dataclass(frozen=True)
class CallerHangUp:
    flushed: asyncio.Event


@dataclass
class Ask:
    cue: str
    reply_pattern: str


@dataclass
class ThinkPause:
    cue_first: str
    gap_s: float
    cue_rest: str


@dataclass
class BargeIn:
    elicit_cue: str
    interrupt_cue: str
    injected: bool
    let_agent_speak_s: float = 1.6


@dataclass
class WaitForEnd:
    pass


@dataclass
class BridgeRun:
    rec_a: list = field(default_factory=list)
    rec_c: list = field(default_factory=list)
    marks: dict = field(default_factory=dict)
    conv: ConvResult = field(default_factory=lambda: ConvResult("", "", []))
    caller_usd: float | None = None
    caller_voice_usd: float | None = None
    caller_coach_usd: float | None = None
    overlap_s: float = 0.0
    error: str | None = None
    termination: dict | None = None
    events: list[dict] = field(default_factory=list)
    transcript_events: list[dict] = field(default_factory=list)
    caller_usage: list[dict | None] = field(default_factory=list)
    caller_events: list[dict] = field(default_factory=list)
    caller_billing: dict | None = None
    audio_frames: list[dict] = field(default_factory=list)
    caller_model: str | None = None
    assistant_playback_pcm: bytearray = field(default_factory=bytearray, repr=False)
    caller_audio_pcm: bytes = b""
    assistant_audio_pcm: bytes = b""

    def observe_playback(self, frame: dict, event: dict) -> None:
        elapsed = event["at"] - self.marks["recording_started"]
        if frame["type"] == "audio":
            record_pcm(self.assistant_playback_pcm, base64.b64decode(frame["audio"]), elapsed)
        elif frame["type"] == "stop_playback" or (frame["type"] == "user_speaking" and frame["speaking"]):
            del self.assistant_playback_pcm[round(elapsed * PCM_RATE) * 2 :]


def _playback_evidence(pcm: bytes, spans: list[tuple[str | None, int, int]], injected_items: dict[str, bool]) -> dict:
    item_spans = [
        {
            "item_id": item_id,
            "offset_bytes": offset,
            "bytes": size,
            "rms": round(pcm16_rms(pcm[offset : offset + size]), 1),
            "injected": injected_items.get(item_id),
        }
        for item_id, offset, size in spans
    ]
    item_id = item_spans[0]["item_id"] if len(item_spans) == 1 else None
    return {"item_id": item_id, "injected": injected_items.get(item_id), "item_spans": item_spans}


@asynccontextmanager
async def recorded_web_call(
    token: str,
    assistant_id: str,
    run: BridgeRun,
    playback_budget: float,
    base_url: str,
) -> AsyncIterator[WebCall]:
    player = AudioBuffer(playback_budget)
    injected_items: dict[str, bool] = {}
    buffers = {"caller": bytearray(), "assistant": bytearray()}
    began = time.monotonic()
    run.marks["recording_started"] = began

    def record(direction: str, pcm: bytes, at: float) -> None:
        offset = record_pcm(buffers[direction], pcm, at - began)
        run.audio_frames.append(
            {
                "direction": direction,
                "at": at,
                "bytes": len(pcm),
                "rms": round(pcm16_rms(pcm), 1),
                "pending_bytes": len(player.pending) if direction == "assistant" else 0,
                "recording_offset_bytes": offset,
            }
        )

    def observed(frame: dict, event: dict) -> None:
        if frame.get("type") == "audio":
            player.append(base64.b64decode(frame["audio"]), frame.get("item_id"))
            if item_id := frame.get("item_id"):
                injected_items[item_id] = frame.get("injected") is True
        elif frame.get("type") == "stop_playback" or (frame.get("type") == "user_speaking" and frame.get("speaking")):
            run.events.append({"type": "playback_discarded", "at": event["at"], "bytes": player.clear()})

    def sent(frame: dict, event: dict) -> None:
        if frame.get("type") == "audio":
            record("caller", base64.b64decode(frame["audio"]), event["at"])
            if "clip_offset_bytes" in event:
                run.audio_frames[-1]["clip_offset_bytes"] = event["clip_offset_bytes"]

    async def play() -> None:
        while True:
            at = time.monotonic()
            pcm = player.frame(at)
            record("assistant", pcm, at)
            run.audio_frames[-1].update(_playback_evidence(pcm, player.frame_spans, injected_items))
            for transition in player.take_transitions():
                await call.send(transition)
            await asyncio.sleep(FRAME_MS / 1000)

    async with web_call(token, assistant_id, base_url) as call:
        call.playback = player
        run.events = call.events
        call.hooks.extend((observed, run.observe_playback))
        call.send_hooks.append(sent)
        task = asyncio.create_task(play())
        try:
            yield call
        finally:
            drain = asyncio.create_task(call.drain_playback(playback_budget))
            try:
                await asyncio.wait((drain, task), return_when=asyncio.FIRST_COMPLETED)
            finally:
                drain.cancel()
                task.cancel()
                results = await asyncio.gather(drain, task, return_exceptions=True)
                for result in results:
                    if isinstance(result, Exception):
                        call.error = call.error or f"recorded playback failed: {type(result).__name__}"
                run.termination = call.ended_frame
                run.error = call.error
                run.caller_audio_pcm = bytes(buffers["caller"])
                run.assistant_audio_pcm = bytes(buffers["assistant"])
                run.events.append(
                    {
                        "type": "playback_drained",
                        "at": time.monotonic(),
                        "bytes": len(player.pending),
                        "complete": player.drained(time.monotonic()),
                    }
                )


def format_caller_cost(cost: float | None, digits: int) -> str:
    return "unknown" if cost is None else f"${cost:.{digits}f}"


def add_caller_cost(total: float | None, cost: float | None) -> float | None:
    return None if total is None or cost is None else total + cost


def listening_pcm(run: BridgeRun) -> bytes:
    terminal = run.termination
    if run.error or not run.assistant_playback_pcm or not terminal:
        return b""
    if terminal["type"] not in {"call_ended", "server_end", "caller_hang_up"}:
        return b""
    if any(
        event.get("reason") in {"reconnect_failed", "provider_closed"}
        or (terminal["type"] == "caller_hang_up" and event["type"] in {"end_send_failure", "settlement_timeout"})
        for event in chain((terminal,), run.events)
    ):
        return b""
    drain = next((e for e in reversed(run.events) if e["type"] == "playback_drained"), None)
    if terminal["type"] == "call_ended":
        if not drain or not drain["complete"]:
            return b""
        terminal = next(e for e in run.events if e["type"] == "call_ended")
    caller_end = terminal["at"]
    end = drain["at"] if drain else caller_end
    limit = max(0, round((end - run.marks["recording_started"]) * PCM_RATE) * 2)
    assistant = memoryview(run.assistant_playback_pcm)[:limit]
    caller = bytearray()
    previous_end = None
    for row in run.audio_frames:
        if row["direction"] != "caller":
            continue
        src, size = row["recording_offset_bytes"], row["bytes"]
        remaining = round((caller_end - row["at"]) * PCM_RATE) * 2
        if remaining <= 0:
            break
        pcm = run.caller_audio_pcm[src : src + min(size, remaining)]
        clip_offset = row.get("clip_offset_bytes")
        if clip_offset == 0 or previous_end is None or (clip_offset is None and src - previous_end >= FRAME_BYTES):
            caller.extend(bytes(max(0, src - len(caller))))
        if clip_offset is None and not any(pcm):
            previous_end = None
            continue
        caller.extend(pcm)
        previous_end = src + size
    caller = memoryview(caller)[:limit]
    mix = np.zeros(limit // 2, dtype=np.int32)
    for track in (assistant, caller):
        samples = np.frombuffer(track, dtype="<i2")
        mix[: len(samples)] += samples
    if mix.max(initial=0) > 32767 or mix.min(initial=0) < -32768:
        peak = np.abs(mix).max()
        mix = np.rint(mix * (32767 / peak))
    return mix.astype("<i2").tobytes()


def save_bridge_run(run: BridgeRun, directory: Path, metadata: dict) -> None:
    directory.mkdir(parents=True, exist_ok=False)
    result = vars(run).copy()
    result["conv"] = asdict(run.conv)
    result.pop("assistant_playback_pcm")
    tracks = {side: result.pop(f"{side}_audio_pcm") for side in ("caller", "assistant")}
    (directory / "run.json").write_text(
        json.dumps({"metadata": metadata, "result": result}, ensure_ascii=False, indent=2)
    )
    for side in ("caller", "assistant", "listening"):
        pcm = listening_pcm(run) if side == "listening" else tracks[side]
        if pcm:
            with wave.open(str(directory / f"{side}.wav"), "wb") as recording:
                recording.setnchannels(1)
                recording.setsampwidth(2)
                recording.setframerate(PCM_RATE)
                recording.writeframes(pcm)


def merge_intervals(times: list[float], span: float) -> list[list[float]]:
    return _coalesce_intervals([[time, time + span] for time in times])


def _coalesce_intervals(intervals: list[list[float]]) -> list[list[float]]:
    out = []
    for start, end in sorted(intervals):
        if out and start <= out[-1][1] + 1e-9:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def intersect_len(a: list[list[float]], b: list[list[float]]) -> float:
    a, b = _coalesce_intervals(a), _coalesce_intervals(b)
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi > lo:
            total += hi - lo
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def score_emission_overlap(rec_a: list[tuple[float, str]], rec_c: list[tuple[float, str]]) -> float:
    span = FRAME_MS / 1000
    a = merge_intervals([t for t, k in rec_a if k == "audio"], span)
    c = merge_intervals([t for t, k in rec_c if k == "caller_audio"], span)
    return round(intersect_len(a, c), 3)


def caller_usd(usage: TokenUsage | None) -> float | None:
    if usage is None:
        return None
    return sum((qty * REALTIME_CALLER_RATES.get(unit, 0.0) for unit, qty in usage.to_units().items()), 0.0)


def caller_usage(raw: dict | None) -> TokenUsage | None:
    if not isinstance(raw, dict) or not all(
        type(raw.get(key)) is int and raw[key] >= 0 for key in ("input_tokens", "output_tokens")
    ):
        return None
    details = {}
    for side in ("input", "output"):
        bucket = raw.get(f"{side}_token_details")
        if bucket is None:
            bucket = {}
        if not isinstance(bucket, dict):
            return None
        counts = [bucket.get(unit, 0) for unit in ("text_tokens", "audio_tokens")]
        if any(type(count) is not int or count < 0 for count in counts) or sum(counts) != raw[f"{side}_tokens"]:
            return None
        details[side] = bucket
    cached = details["input"].get("cached_tokens", 0 if raw["input_tokens"] == 0 else None)
    cache = details["input"].get("cached_tokens_details")
    if cache is None:
        cache = {}
    if type(cached) is not int or cached < 0 or not isinstance(cache, dict):
        return None
    counts = [cache.get(unit, 0) for unit in ("text_tokens", "audio_tokens")]
    if any(type(count) is not int or count < 0 for count in counts) or sum(counts) != cached:
        return None
    if any(cache.get(unit, 0) > details["input"].get(unit, 0) for unit in ("text_tokens", "audio_tokens")):
        return None
    usage = TokenUsage()
    usage.update_from_openai(raw, cached_inclusive=True)
    return usage


def telephony_degrade(pcm24: bytes, snr_db: float | None) -> bytes:
    a = np.frombuffer(ffmpeg(pcm24, PCM_RATE, 16000), dtype=np.int16).astype(np.float32) / 32768.0
    a = degrade_via_8k(a)
    if snr_db is not None:
        a = add_noise(a, snr_db)
    return ffmpeg(s16(a), 16000, PCM_RATE)


def last_audio_at(rec: list[tuple[float, str]]) -> float:
    return max((t for t, k in rec if k == "audio"), default=0.0)


def clip_end_after(rec: list[tuple[float, str]], since: float) -> float:
    after = sorted(t for t, k in rec if k == "audio" and t >= since)
    if not after:
        return 0.0
    end = after[0]
    for t in after[1:]:
        if t - end > CLIP_GAP_S:
            break
        end = t
    return end


async def wait_quiet(rec: list, quiet_s: float, timeout: float) -> bool:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        last = last_audio_at(rec)
        if last and time.monotonic() - last >= quiet_s:
            return True
        await asyncio.sleep(0.1)
    return False


def elevenlabs_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY") or dotenv_values(Path(__file__).resolve().parents[3] / ".env").get(
        "ELEVENLABS_API_KEY"
    )
    if not key:
        raise ValueError("ELEVENLABS_API_KEY is missing")
    return key


def preflight(model: CallerModel) -> None:
    match model:
        case CallerModel.ELEVEN_MINI | CallerModel.ELEVEN_MAX:
            elevenlabs_key()
        case CallerModel.REALTIME | CallerModel.LIVE:
            if not CONFIG.OPENAI_API_KEY:
                sys.exit("OPENAI_API_KEY is empty — the caller leg needs it")
    host = API_BASE_URL.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    if host not in ("localhost", "127.0.0.1"):
        sys.exit(
            f"Refusing non-local host {host!r}: assistant OUTPUT goes to the caller provider — use a synthetic localhost workspace only"
        )


@dataclass(frozen=True)
class RealtimeCaller:
    model: CallerModel
    eagerness: str
    tools: tuple[dict, ...]
    coach: CallerCoach

    @property
    def live(self) -> bool:
        return self.model == CallerModel.LIVE

    @property
    def turned(self) -> bool:
        return False

    @property
    def elevenlabs(self) -> bool:
        return self.model in (CallerModel.ELEVEN_MINI, CallerModel.ELEVEN_MAX)

    def connection(self) -> tuple[str, dict]:
        url, headers = openai_connection_params(CallerModel.REALTIME.value)
        return (LIVE_WS_URL if self.live else url), headers

    def start_frame(self, instructions: str, free: bool) -> dict:
        if self.elevenlabs:
            return {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "model": self.model.value,
                    "instructions": instructions,
                    "output_modalities": ["audio"],
                    "max_duration_seconds": int(BRIDGE_WALL_CLOCK_S),
                    "audio": {
                        "input": {
                            "format": BROWSER_AUDIO_FORMAT,
                            "transcription": {"language": "ru"},
                            "turn_detection": {
                                "type": "semantic_vad",
                                "eagerness": self.eagerness,
                                "create_response": free,
                                "interrupt_response": True,
                            },
                        },
                        "output": {"format": {"type": "audio/pcm"}, "voice": ELEVEN_VOICE},
                    },
                    "tools": list(self.tools),
                },
            }
        if self.live:
            if self.coach == CallerCoach.MANAGED:
                instructions += (
                    "\nУ тебя есть частный помощник по заданию. Перед изменением условий или возвращением "
                    "к незавершённому вопросу делегируй ему проверку следующего шага. "
                    "Пока он думает, слушай собеседника. Не озвучивай внутренние подсказки."
                )
            return live_session_start(instructions, CALLER_VOICE, self.coach)
        return build_openai_session_update(
            model=CallerModel.REALTIME.value,
            voice=CALLER_VOICE,
            system_message=instructions,
            tools=list(self.tools),
            turn_detection={
                "type": "semantic_vad",
                "eagerness": self.eagerness,
                "create_response": free,
                "interrupt_response": True,
            },
            arm_turn_detection=True,
            audio_format=BROWSER_AUDIO_FORMAT,
        )

    def input_frame(self, pcm: bytes) -> dict:
        kind = "session.input_audio.append" if self.live else "input_audio_buffer.append"
        return {"type": kind, "audio": base64.b64encode(pcm).decode()}


@dataclass(frozen=True)
class GeminiCaller:
    model: str
    hang_up: bool

    @property
    def live(self) -> bool:
        return False

    @property
    def turned(self) -> bool:
        return True

    def connection(self) -> tuple[str, dict]:
        return f"{GEMINI_WS_URL}?key={CONFIG.GOOGLE_API_KEY}", {}

    def start_frame(self, instructions: str, free: bool) -> dict:
        return {
            "setup": {
                "model": f"models/{self.model}",
                "generationConfig": {"responseModalities": ["AUDIO"]},
                "systemInstruction": {"parts": [{"text": instructions}]},
                "outputAudioTranscription": {},
                "tools": [
                    {
                        "functionDeclarations": [
                            {"name": "hang_up", "description": HANG_UP_TOOL["description"], "behavior": "BLOCKING"},
                        ]
                    }
                ]
                if self.hang_up
                else [],
            }
        }

    def input_frame(self, pcm: bytes) -> dict:
        pcm16k = resample_pcm16(pcm, PCM_RATE, GEMINI_IN_RATE)
        return {
            "realtimeInput": {
                "audio": {"data": base64.b64encode(pcm16k).decode(), "mimeType": f"audio/pcm;rate={GEMINI_IN_RATE}"}
            }
        }


CallerLeg = RealtimeCaller | GeminiCaller


@asynccontextmanager
async def caller_socket(caller: CallerLeg, instructions: str, free: bool) -> AsyncIterator:
    frame = caller.start_frame(instructions, free)
    if isinstance(caller, RealtimeCaller) and caller.elevenlabs:
        async with httpx2.AsyncClient(timeout=LIVE_START_TIMEOUT, follow_redirects=False) as client:
            response = await client.post(
                f"{ELEVEN_API_URL}/convai/realtime/client_secrets",
                headers={"xi-api-key": elevenlabs_key()},
                json={"session": frame["session"], "expires_after": {"seconds": 60}},
            )
            response.raise_for_status()
            data = response.json()
            session = data.get("session") or {}
            if session.get("model") != caller.model or not data.get("value"):
                raise ValueError("ElevenLabs did not bind the requested caller model")
            url, headers = ELEVEN_WS_URL, {"Authorization": f"Bearer {data['value']}"}
    else:
        url, headers = caller.connection()
    async with websockets.connect(url, additional_headers=headers, max_size=None) as socket:
        if not isinstance(caller, RealtimeCaller) or not caller.elevenlabs:
            await socket.send(json.dumps(frame))
        yield socket


async def elevenlabs_billing(conversation_id: str) -> dict:
    async with httpx2.AsyncClient(timeout=LIVE_CLOSE_TIMEOUT, follow_redirects=False) as client:
        for attempt in range(ELEVEN_COST_ATTEMPTS):
            response = await client.get(
                f"{ELEVEN_API_URL}/convai/conversations/{conversation_id}",
                headers={"xi-api-key": elevenlabs_key()},
            )
            response.raise_for_status()
            data = response.json()
            if data.get("conversation_id") != conversation_id:
                raise ValueError("ElevenLabs billing conversation mismatch")
            metadata = data.get("metadata") or {}
            billing = {
                "conversation_id": conversation_id,
                "status": data.get("status"),
                "currency": "USD",
                **{key: metadata.get(key) for key in ("cost", "cost_fiat", "charging", "call_duration_secs")},
            }
            if data.get("status") in {"done", "failed"}:
                return billing
            if attempt + 1 < ELEVEN_COST_ATTEMPTS:
                await asyncio.sleep(1)
        return billing


def elevenlabs_cost(billing: dict | None) -> float | None:
    if not billing or billing.get("status") not in {"done", "failed"}:
        return None
    price = billing.get("cost_fiat")
    if type(price) not in (int, float) or not math.isfinite(price) or price < 0:
        return None
    return price


def premature_hang_up(transcript_events: list[dict], caller_spoke: bool) -> bool:
    if caller_spoke:
        return False
    for event in reversed(transcript_events):
        match event.get("speaker"):
            case "assistant":
                return str(event.get("text") or "").rstrip().endswith("?")
            case "user" | "caller":
                return False
    return False


def caller_leg(caller: str, caller_model: str, eagerness: str, hang_up: bool) -> CallerLeg:
    match caller:
        case "gemini":
            return GeminiCaller(caller_model, hang_up)
        case "live":
            return RealtimeCaller(CallerModel.LIVE, eagerness, (), CallerCoach.OFF)
        case _:
            return RealtimeCaller(CallerModel.REALTIME, eagerness, (HANG_UP_TOOL,) if hang_up else (), CallerCoach.OFF)


async def bridge_run(
    auth: AuthHeaders,
    assistant_id: str,
    instructions: str,
    caller: CallerLeg,
    beats: list,
    telephony: bool,
    snr_db: float | None,
) -> BridgeRun:
    free = not beats
    if isinstance(caller, RealtimeCaller) and caller.coach != CallerCoach.OFF and not caller.live:
        raise ValueError("Caller coaching is a GPT-Live-only experiment")
    if caller.live and (not free or caller.tools):
        raise ValueError(
            "GPT-Live supports continuous free callers without caller tools; beat completion is not a Live event"
        )
    if caller.turned and not free:
        raise ValueError("Gemini callers run only the continuous free mode; beats are an OpenAI realtime contract")
    run = BridgeRun(caller_model=caller.model if isinstance(caller.model, str) else caller.model.value)
    rec_a, rec_c, marks = run.rec_a, run.rec_c, run.marks
    notices: list[str] = []
    tools: list[str] = []
    tool_args: dict[str, str] = {}
    caller_pcm = bytearray()
    turn_chunks: asyncio.Queue[bytes | CallerHangUp | None] = asyncio.Queue()
    turn_pcm = bytearray()
    playback_generation = 0
    caller_text = bytearray()
    delegations: dict[str, str] = {}
    state = {
        "ended": False,
        "queued_audio_chunks": 0,
        "stream_audio_bytes": 0,
        "hang_up_declines": 0,
        "directed_response": None,
        "directed_pending": False,
    }
    ended = asyncio.Event()
    caller_done = asyncio.Event()
    caller_ready = asyncio.Event()
    caller_closed = asyncio.Event()
    assistant_audio = AudioBuffer(BRIDGE_WALL_CLOCK_S)
    injected_items: dict[str, bool] = {}
    streamed_caller = AudioBuffer(BRIDGE_WALL_CLOCK_S)
    caller_output = AudioBuffer(BRIDGE_WALL_CLOCK_S)
    response_items: dict[str, set[str]] = {}
    cancelled_responses: set[str] = set()
    finished_responses: set[str] = set()
    phone_audio = StreamingPhoneAudio(snr_db, PHONE_NOISE_SEED) if telephony and free and not caller.turned else None
    caller_recording = bytearray()
    assistant_recording = bytearray()
    marks["recording_started"] = time.monotonic()
    children: list[asyncio.Task] = []
    lock_b = asyncio.Lock()
    ws_b = None

    def record_audio(direction: str, pcm: bytes, at: float, pending_bytes: int) -> None:
        recording = {"caller": caller_recording, "assistant": assistant_recording}[direction]
        offset = record_pcm(recording, pcm, at - marks["recording_started"])
        rms = pcm16_rms(pcm)
        run.audio_frames.append(
            {
                "direction": direction,
                "at": at,
                "rms": round(rms, 1),
                "pending_bytes": pending_bytes,
                "bytes": len(pcm),
                "recording_offset_bytes": offset,
            }
        )
        if direction == "caller" and rms > AUDIBLE_RMS:
            rec_c.append((at, "caller_audio"))

    def observe_caller(frame: dict, event: dict) -> None:
        if frame.get("type") == "audio":
            pending = len(turn_pcm) + state["stream_audio_bytes"] if caller.turned else len(streamed_caller.pending)
            record_audio("caller", base64.b64decode(frame["audio"]), event["at"], pending)
            if "clip_offset_bytes" in event:
                run.audio_frames[-1]["clip_offset_bytes"] = event["clip_offset_bytes"]

    def pending_audio() -> dict:
        if caller.turned:
            return {
                "queued_audio_chunks": state["queued_audio_chunks"],
                "buffered_audio_bytes": len(turn_pcm),
                "stream_audio_bytes": state["stream_audio_bytes"],
            }
        return {"buffered_audio_bytes": len(caller_pcm) + len(streamed_caller.pending)}

    def terminate(event: dict) -> None:
        event = {**event, "at": time.monotonic(), **pending_audio()}
        run.events.append(event)
        if run.termination is None:
            run.termination = event
        state["ended"] = True
        ended.set()

    def child_finished(task: asyncio.Task) -> None:
        name = task.get_name()
        if task.cancelled():
            run.events.append({"type": "task_cancelled", "task": name, "at": time.monotonic()})
            return
        error = task.exception()
        if error is not None:
            detail = f"{name}: {type(error).__name__}: {error}"
            run.error = f"{run.error}; {detail}" if run.error else detail
            terminate({"type": "task_failure", "task": name, "error": detail})
        elif not state["ended"]:
            socket = {"assistant_receiver": call.ws, "caller_receiver": ws_b}.get(name)
            run.error = f"{name} closed without a terminal event"
            terminate(
                {
                    "type": "task_closed",
                    "task": name,
                    "close_code": getattr(socket, "close_code", None),
                    "close_reason": getattr(socket, "close_reason", None),
                }
            )
        else:
            run.events.append({"type": "task_complete", "task": name, "at": time.monotonic()})

    def spawn(coroutine, name: str) -> asyncio.Task:
        task = asyncio.create_task(coroutine, name=name)
        children.append(task)
        task.add_done_callback(child_finished)
        return task

    async def send_b(obj: dict) -> None:
        async with lock_b:
            await ws_b.send(json.dumps(obj))

    def observe_assistant(frame: dict, event: dict) -> None:
        t = event["at"]
        match frame.get("type"):
            case "session.started":
                run.events.append({**frame, "at": t})
            case "audio":
                audio = base64.b64decode(frame["audio"])
                run.conv.audio_bytes += len(audio)
                run.events.append({"type": "audio", "at": t, "bytes": len(audio)})
                rec_a.append((t, "audio"))
                assistant_audio.append(audio, frame.get("item_id"))
                if item_id := frame.get("item_id"):
                    injected_items[item_id] = frame.get("injected") is True
            case "stop_playback":
                run.events.append({**frame, "at": t, "discarded_audio_bytes": assistant_audio.clear()})
            case "user_speaking":
                speaking = frame.get("speaking")
                rec_a.append((t, "user_on" if speaking else "user_off"))
                run.events.append(
                    {**frame, "at": t, "discarded_audio_bytes": assistant_audio.clear() if speaking else 0}
                )
            case "transcript":
                rec_a.append((t, "transcript"))
                run.transcript_events.append({**frame, "at": t})
            case "tool_call":
                rec_a.append((t, "tool_call"))
                run.events.append({**frame, "at": t})
                name = frame.get("name", "")
                tools.append(name)
                if frame.get("arguments"):
                    tool_args[name] = str(frame["arguments"])
            case "test_mode":
                notices.append(frame.get("message", ""))
            case "handoff":
                rec_a.append((t, "handoff"))
                run.events.append({**frame, "at": t})
            case "call_ended":
                rec_a.append((t, "call_ended"))
                terminate({"type": "server_end", "reason": frame.get("reason"), "frame": frame})
            case "error":
                run.error = frame.get("message") or "assistant error frame"
                rec_a.append((t, "error"))
                terminate({"type": "server_error", "source": "assistant", "frame": frame})

    async def assistant_receiver() -> None:
        await call.done.wait()

    async def recv_openai() -> None:
        async for raw in ws_b:
            m = json.loads(raw)
            t = time.monotonic()
            event = {key: value for key, value in m.items() if key != "delta" or "audio" not in m.get("type", "")}
            if isinstance(event.get("session"), dict):
                event["session"] = {key: value for key, value in event["session"].items() if key != "client_secret"}
            run.caller_events.append({**event, "at": t})
            match m.get("type"):
                case "session.created":
                    if isinstance(caller, RealtimeCaller) and caller.elevenlabs:
                        session = m.get("session") or {}
                        if session.get("model") != caller.model:
                            raise ValueError("ElevenLabs connected the wrong caller model")
                        caller_ready.set()
                case "session.started":
                    caller_ready.set()
                case "response.created":
                    if response_id := (m.get("response") or {}).get("id"):
                        if not free and response_id not in finished_responses:
                            if not state["directed_pending"] or state["directed_response"] is not None:
                                raise ValueError("Unrequested directed caller response")
                            state["directed_response"] = response_id
                        response_items.setdefault(response_id, set())
                case "response.output_audio.delta" | "session.output_audio.delta":
                    caller_done.clear()
                    pcm = base64.b64decode(m["delta"])
                    response_id, item_id = m.get("response_id"), m.get("item_id")
                    if not free and response_id != state["directed_response"]:
                        continue
                    if isinstance(caller, RealtimeCaller) and caller.elevenlabs and (not response_id or not item_id):
                        raise ValueError("ElevenLabs audio lacks response/item ownership")
                    if response_id in cancelled_responses:
                        continue
                    if response_id and item_id:
                        response_items.setdefault(response_id, set()).add(item_id)
                    if free:
                        streamed_caller.append(pcm, item_id)
                    else:
                        caller_pcm.extend(pcm)
                case "response.output_audio.done":
                    rec_c.append((t, "caller_done"))
                case "response.output_audio_transcript.done":
                    run.transcript_events.append(
                        {"type": "transcript", "at": t, "speaker": "caller", "text": m.get("transcript", "")}
                    )
                case "input_audio_buffer.speech_started":
                    rec_c.append((t, "caller_speech_on"))
                    if free:
                        cancelled_responses.update(response_items.keys() - finished_responses)
                        item_ids = {item for item, _ in streamed_caller.segments if item}
                        item_ids.update(item for item, _ in caller_output.segments if item)
                        for response_id, items in response_items.items():
                            if items & item_ids:
                                cancelled_responses.add(response_id)
                        positions = {item: streamed_caller.played.get(item, 0) for item in item_ids}
                        discarded = streamed_caller.clear() + caller_output.clear()
                        run.events.append(
                            {"type": "caller_playback_interrupted", "at": t, "discarded_audio_bytes": discarded}
                        )
                        for item_id, played in positions.items():
                            await send_b(
                                {
                                    "type": "conversation.item.truncate",
                                    "item_id": item_id,
                                    "content_index": 0,
                                    "audio_end_ms": played * 1000 // (PCM_RATE * 2),
                                }
                            )
                case "input_audio_buffer.speech_stopped":
                    rec_c.append((t, "caller_speech_off"))
                case "response.function_call_arguments.done":
                    if m.get("name") == "hang_up":
                        if not any(tool.get("name") == "hang_up" for tool in caller.tools):
                            raise ValueError("QA caller invoked an unoffered hang_up tool")
                        terminate({"type": "caller_hang_up", "call": m})
                case "response.done":
                    response = m.get("response") or {}
                    run.caller_usage.append(response.get("usage"))
                    if not free and response.get("id") == state["directed_response"]:
                        if response.get("status") != "completed":
                            raise ValueError("Directed caller response did not complete")
                        state["directed_pending"] = False
                        caller_done.set()
                    if response.get("id"):
                        finished_responses.add(response["id"])
                    if response.get("status") == "cancelled" and response.get("id"):
                        response_id = response["id"]
                        cancelled_responses.add(response_id)
                        items = response_items.get(response_id, set())
                        pending = {item for item, _ in (*streamed_caller.segments, *caller_output.segments)} & items
                        discarded = streamed_caller.discard_items(items) + caller_output.discard_items(items)
                        run.events.append(
                            {
                                "type": "caller_response_cancelled",
                                "at": t,
                                "response_id": response_id,
                                "discarded_audio_bytes": discarded,
                            }
                        )
                        for item_id in pending:
                            await send_b(
                                {
                                    "type": "conversation.item.truncate",
                                    "item_id": item_id,
                                    "content_index": 0,
                                    "audio_end_ms": streamed_caller.played.get(item_id, 0) * 1000 // (PCM_RATE * 2),
                                }
                            )
                case "session.closed":
                    caller_closed.set()
                    if not state["ended"]:
                        run.error = f"caller finalized unexpectedly: {m.get('reason')}"
                        terminate({"type": "server_error", "source": "caller", "frame": m})
                    return
                case "session.delegation.created":
                    delegation = m.get("delegation") or {}
                    delegation_id, response_id = delegation.get("id"), delegation.get("response_id")
                    if (
                        caller.coach != CallerCoach.MANAGED
                        or delegation.get("target") != "responses"
                        or not delegation_id
                        or not response_id
                        or (delegation_id in delegations and delegations[delegation_id] != response_id)
                    ):
                        run.error = "QA caller requested unsupported or excess backend work"
                        terminate({"type": "server_error", "source": "caller", "frame": m})
                    else:
                        delegations[delegation_id] = response_id
                        if len(delegations) > MAX_CALLER_DELEGATIONS:
                            run.error = "QA caller exceeded its delegation budget"
                            terminate({"type": "server_error", "source": "caller", "frame": m})
                case "response.event":
                    event = m.get("event") or {}
                    if (
                        caller.coach != CallerCoach.MANAGED
                        or m.get("delegation_id") not in delegations
                        or event.get("type") in {"response.failed", "response.incomplete"}
                        or (
                            event.get("type") == "response.output_item.done"
                            and (event.get("item") or {}).get("type") not in {"message", "reasoning"}
                        )
                        or (
                            event.get("response") is not None
                            and event["response"].get("id") != delegations.get(m.get("delegation_id"))
                        )
                    ):
                        run.error = "Unexpected or failed caller coaching work"
                        terminate({"type": "server_error", "source": "caller", "frame": m})
                case "error":
                    run.error = f"caller error: {(m.get('error') or {}).get('message') or 'caller error frame'}"
                    terminate({"type": "server_error", "source": "caller", "frame": m})

    async def recv_gemini() -> None:
        nonlocal playback_generation
        async for raw in ws_b:
            m = json.loads(raw if isinstance(raw, str) else raw.decode())
            t = time.monotonic()
            if "usageMetadata" in m:
                run.caller_usage.append(m["usageMetadata"])
            content = m.get("serverContent") or {}
            for part in (content.get("modelTurn") or {}).get("parts", []):
                data = (part.get("inlineData") or {}).pop("data", None)
                if data:
                    turn_chunks.put_nowait(base64.b64decode(data))
                    state["queued_audio_chunks"] += 1
            run.caller_events.append({**m, "at": t})
            if content.get("interrupted"):
                playback_generation += 1
                while not turn_chunks.empty():
                    turn_chunks.get_nowait()
                state["queued_audio_chunks"] = 0
                turn_pcm.clear()
            transcript = (content.get("outputTranscription") or {}).get("text")
            if transcript:
                caller_text.extend(transcript.encode())
            if content.get("turnComplete"):
                turn_chunks.put_nowait(None)
                if caller_text:
                    run.transcript_events.append(
                        {
                            "type": "transcript",
                            "at": t,
                            "speaker": "caller",
                            "text": caller_text.decode(errors="ignore"),
                        }
                    )
                    caller_text.clear()
            for function_call in (m.get("toolCall") or {}).get("functionCalls", []):
                if function_call.get("name") != "hang_up":
                    continue
                if not caller.hang_up:
                    raise ValueError("QA caller invoked an unoffered hang_up tool")
                if state["hang_up_declines"] < MAX_HANG_UP_DECLINES and premature_hang_up(
                    run.transcript_events, bool(caller_text)
                ):
                    state["hang_up_declines"] += 1
                    run.events.append({"type": "caller_hang_up_declined", "call": function_call, "at": t})
                    await send_b(
                        {
                            "toolResponse": {
                                "functionResponses": [
                                    {
                                        "id": function_call.get("id"),
                                        "name": "hang_up",
                                        "response": {"error": HANG_UP_DECLINED},
                                    }
                                ]
                            }
                        }
                    )
                    continue
                run.events.append(
                    {"type": "caller_hang_up_requested", "call": function_call, "at": t, **pending_audio()}
                )
                flushed = asyncio.Event()
                turn_chunks.put_nowait(CallerHangUp(flushed))
                for _ in range(int(HANG_UP_FLUSH_S * 1000 / FRAME_MS)):
                    if flushed.is_set() or state["ended"]:
                        break
                    await asyncio.sleep(FRAME_MS / 1000)
                terminate({"type": "caller_hang_up", "call": function_call})
                return

    async def caller_keepalive() -> None:
        deadline = time.monotonic()
        while not state["ended"]:
            at = time.monotonic()
            pcm = assistant_audio.frame(at)
            evidence = _playback_evidence(pcm, assistant_audio.frame_spans, injected_items)
            if free:
                await send_b(caller.input_frame(pcm))
            record_audio("assistant", pcm, at, len(assistant_audio.pending))
            run.audio_frames[-1].update(evidence)
            for transition in assistant_audio.take_transitions():
                await call.send(transition)
            deadline = max(deadline + FRAME_MS / 1000, time.monotonic())
            await asyncio.sleep(max(0, deadline - time.monotonic()))

    async def stream_to_a(pcm: bytes) -> float:
        last = time.monotonic()
        generation = playback_generation
        state["stream_audio_bytes"] = len(pcm)
        for i in range(0, len(pcm), FRAME_BYTES):
            if generation != playback_generation:
                break
            chunk = pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
            await call.send(audio_frame(chunk), None if free else i)
            state["stream_audio_bytes"] -= min(FRAME_BYTES, len(pcm) - i)
            last = time.monotonic()
            await asyncio.sleep(FRAME_MS / 1000)
        state["stream_audio_bytes"] = 0
        return last

    async def caller_say(cue: str) -> bytes:
        caller_pcm.clear()
        caller_done.clear()
        state["directed_response"] = None
        state["directed_pending"] = True
        await send_b(
            {
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": cue}]},
            }
        )
        await send_b({"type": "response.create"})
        await asyncio.wait_for(caller_done.wait(), timeout=RESPONSE_TIMEOUT)
        if not caller_pcm:
            raise ValueError("Directed caller completed without audio")
        return bytes(caller_pcm)

    async def drain_continuous() -> None:
        deadline = time.monotonic()
        while not state["ended"]:
            item_id = streamed_caller.segments[0][0] if streamed_caller.segments else None
            pcm = streamed_caller.frame(time.monotonic())
            caller_output.append(phone_audio.process(pcm, False) if phone_audio else pcm, item_id)
            frame = caller_output.frame(time.monotonic())
            await call.send(audio_frame(frame))
            deadline = max(deadline + FRAME_MS / 1000, time.monotonic())
            await asyncio.sleep(max(0, deadline - time.monotonic()))

    async def drain_turned() -> None:
        turn_has_audio = False
        generation = playback_generation
        while not state["ended"]:
            try:
                chunk = turn_chunks.get_nowait()
            except asyncio.QueueEmpty:
                await stream_to_a(bytes(FRAME_BYTES))
                continue
            if generation != playback_generation:
                turn_has_audio = False
                generation = playback_generation
            if isinstance(chunk, CallerHangUp):
                if turn_has_audio:
                    tail = telephony_degrade(bytes(turn_pcm), snr_db) if telephony else bytes(turn_pcm)
                    turn_pcm.clear()
                    await stream_to_a(tail)
                    if generation == playback_generation:
                        await stream_to_a(bytes(int(TRAILING_SILENCE_S * PCM_RATE) * 2))
                chunk.flushed.set()
                await ended.wait()
                return
            if chunk is not None:
                state["queued_audio_chunks"] -= 1
                turn_pcm.extend(chunk)
                turn_has_audio = turn_has_audio or bool(chunk)
                if not telephony:
                    while len(turn_pcm) >= FRAME_BYTES:
                        frame = bytes(turn_pcm[:FRAME_BYTES])
                        del turn_pcm[:FRAME_BYTES]
                        await stream_to_a(frame)
            elif turn_has_audio:
                tail = telephony_degrade(bytes(turn_pcm), snr_db) if telephony else bytes(turn_pcm)
                turn_pcm.clear()
                turn_has_audio = False
                await stream_to_a(tail)
                if generation == playback_generation:
                    await stream_to_a(bytes(int(TRAILING_SILENCE_S * PCM_RATE) * 2))

    async def caller_turn(cue: str) -> bytes:
        pcm = await caller_say(cue)
        return telephony_degrade(pcm, snr_db) if telephony else pcm

    async def heard_reply(since: float, injected: bool | None) -> dict:
        def onset() -> dict | None:
            return next(
                (
                    {**span, "at": frame["at"] + span["offset_bytes"] / (PCM_RATE * 2)}
                    for frame in run.audio_frames
                    if frame["direction"] == "assistant"
                    for span in frame["item_spans"]
                    if span["rms"] > AUDIBLE_RMS
                    and frame["at"] + span["offset_bytes"] / (PCM_RATE * 2) >= since
                    and (injected is None or span["injected"] is injected)
                ),
                None,
            )

        if not await call.wait_until(lambda _: onset() is not None, RESPONSE_TIMEOUT):
            raise TimeoutError("Directed caller received no audible reply")
        heard = onset()
        if heard is None:
            raise ValueError("Directed caller lost its playback evidence")
        return heard

    async def heard_reply_finished(since: float, reply_pattern: str) -> None:
        await heard_reply(since, None)

        def quiet() -> bool:
            if reply_pattern and not any(
                event.get("speaker") == "assistant"
                and event["at"] >= since
                and not event.get("interrupted")
                and re.search(reply_pattern, event.get("text", ""), re.IGNORECASE)
                for event in fold_transcript_events(run.transcript_events)
            ):
                return False
            last = max(
                frame["at"] + (span["offset_bytes"] + span["bytes"]) / (PCM_RATE * 2)
                for frame in run.audio_frames
                if frame["direction"] == "assistant"
                for span in frame["item_spans"]
                if span["rms"] > AUDIBLE_RMS and frame["at"] + span["offset_bytes"] / (PCM_RATE * 2) >= since
            )
            ended_cleanly = (call.ended_frame or {}).get("reason") == "assistant_request" and not any(
                event["at"] >= since
                and (event["type"] == "stop_playback" or (event["type"] == "user_speaking" and event.get("speaking")))
                for event in run.events
            )
            return assistant_audio.drained(time.monotonic()) and (ended_cleanly or time.monotonic() - last >= QUIET_S)

        if not await call.wait_until(lambda _: quiet(), RESPONSE_TIMEOUT):
            raise TimeoutError("Directed caller reply did not finish")

    async def run_beat(act, idx: int) -> None:
        if isinstance(act, Ask):
            turn_pcm_bytes = await caller_turn(f"[ЗАДАНИЕ: {act.cue}]")
            marks[f"a{idx}.speech_start"] = time.monotonic()
            marks[f"a{idx}.speech_end"] = await stream_to_a(turn_pcm_bytes)
            await call.send_silence(TRAILING_SILENCE_S)
            await heard_reply_finished(marks[f"a{idx}.speech_start"], act.reply_pattern)
        elif isinstance(act, ThinkPause):
            await stream_to_a(await caller_turn(f"[ЗАДАНИЕ: {act.cue_first}]"))
            marks[f"a{idx}.gap_start"] = time.monotonic()
            await call.send_silence(act.gap_s)
            marks[f"a{idx}.gap_end"] = time.monotonic()
            marks[f"a{idx}.speech_end"] = await stream_to_a(await caller_turn(f"[ЗАДАНИЕ: {act.cue_rest}]"))
            await call.send_silence(TRAILING_SILENCE_S)
            await wait_quiet(rec_a, QUIET_S, RESPONSE_TIMEOUT)
        elif isinstance(act, BargeIn):
            elicit = await caller_turn(f"[ЗАДАНИЕ: {act.elicit_cue}]")
            interrupt = await caller_turn(f"[ЗАДАНИЕ: {act.interrupt_cue}]")
            answer_since = time.monotonic()
            marks[f"a{idx}.speech_start"] = answer_since
            marks[f"a{idx}.speech_end"] = await stream_to_a(elicit)
            silence = asyncio.create_task(call.send_silence(RESPONSE_TIMEOUT))
            try:
                onset = await heard_reply(answer_since, act.injected)
                if onset["item_id"] is None:
                    raise ValueError("Directed interruption target has no item identity")
                await asyncio.sleep(max(0, onset["at"] + act.let_agent_speak_s - time.monotonic()))
            finally:
                silence.cancel()
                await asyncio.gather(silence, return_exceptions=True)
            marks[f"a{idx}.barge_start"] = time.monotonic()
            interruption = {
                "type": "directed_interruption",
                "at": marks[f"a{idx}.barge_start"],
                "item_id": onset.get("item_id"),
                "injected": act.injected,
            }
            run.events.append(interruption)
            marks[f"a{idx}.barge_end"] = await stream_to_a(interrupt)
            interruption["target_overlap_seconds"] = intersect_len(
                merge_intervals(
                    [
                        frame["at"]
                        for frame in run.audio_frames
                        if frame["direction"] == "caller"
                        and frame["at"] >= interruption["at"]
                        and frame["rms"] > AUDIBLE_RMS
                    ],
                    FRAME_MS / 1000,
                ),
                [
                    [
                        frame["at"] + span["offset_bytes"] / (PCM_RATE * 2),
                        frame["at"] + (span["offset_bytes"] + span["bytes"]) / (PCM_RATE * 2),
                    ]
                    for frame in run.audio_frames
                    if frame["direction"] == "assistant"
                    for span in frame["item_spans"]
                    if span["item_id"] == interruption["item_id"] and span["rms"] > AUDIBLE_RMS
                ],
            )
            if interruption["target_overlap_seconds"] < FRAME_MS / 1000:
                raise ValueError("Directed interruption missed its target playback")
            await call.send_silence(TRAILING_SILENCE_S)
            await heard_reply_finished(marks[f"a{idx}.barge_end"], "")
        elif isinstance(act, WaitForEnd):
            if not await call.wait_until(lambda current: current.ended, END_SETTLEMENT_TIMEOUT_S):
                raise TimeoutError("Directed journey did not end naturally")
        else:
            raise ValueError("Unknown directed caller beat")

    async def wait_greeting() -> None:
        heard = await call.wait_until(lambda c: c.first_audio_after(0.0) is not None, GREETING_TIMEOUT)
        if not heard:
            return
        await wait_quiet(rec_a, QUIET_S, GREETING_TIMEOUT)
        await asyncio.sleep(VAD_SETTLE_S)

    async def send_end() -> None:
        try:
            await call.send({"type": "end"})
            run.events.append({"type": "client_end_sent", "at": time.monotonic()})
        except Exception as error:
            run.events.append(
                {"type": "end_send_failure", "error": f"{type(error).__name__}: {error}", "at": time.monotonic()}
            )
        if not await call.wait_until(lambda current: current.closed, END_SETTLEMENT_TIMEOUT_S):
            run.events.append({"type": "settlement_timeout", "at": time.monotonic()})

    try:
        async with (
            asyncio.timeout(BRIDGE_WALL_CLOCK_S),
            caller_socket(caller, instructions, free) as ws_b,
            web_call(bearer_token(auth), assistant_id) as call,
        ):
            call.hooks.extend((observe_assistant, run.observe_playback))
            call.send_hooks.append(observe_caller)
            if caller.turned:
                first = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=GEMINI_SETUP_TIMEOUT))
                run.caller_events.append({**first, "at": time.monotonic()})
                if "setupComplete" not in first:
                    run.error = "gemini setup failed"
                    terminate({"type": "setup_failure", "frame": first})
                    return run
            spawn(assistant_receiver(), "assistant_receiver")
            spawn(recv_gemini() if caller.turned else recv_openai(), "caller_receiver")
            try:
                if caller.live or (isinstance(caller, RealtimeCaller) and caller.elevenlabs):
                    await asyncio.wait_for(caller_ready.wait(), timeout=LIVE_START_TIMEOUT)
                spawn(caller_keepalive(), "caller_keepalive")
                if caller.turned:
                    greeting = asyncio.create_task(wait_greeting(), name="caller_greeting")
                    terminal = asyncio.create_task(ended.wait(), name="caller_greeting_end")
                    await asyncio.wait((greeting, terminal), return_when=asyncio.FIRST_COMPLETED)
                    greeting.cancel()
                    terminal.cancel()
                    await asyncio.gather(greeting, terminal, return_exceptions=True)
                if free:
                    drain = None
                    if not state["ended"]:
                        drain = spawn(drain_turned() if caller.turned else drain_continuous(), "caller_drain")
                    if caller.live:
                        await send_b(
                            {
                                "type": "session.instructions.append",
                                "event_id": "caller_begin",
                                "delegation_id": None,
                                "content": LIVE_BEGIN,
                            }
                        )
                    if drain is not None:
                        try:
                            await asyncio.wait_for(ended.wait(), timeout=FREE_WALL_CLOCK_S)
                        except TimeoutError:
                            run.error = run.error or "caller wait timed out"
                            terminate({"type": "timeout", "reason": "caller_wait"})
                        drain.cancel()
                        await asyncio.gather(drain, return_exceptions=True)
                else:
                    await wait_greeting()
                    for i, act in enumerate(beats):
                        if state["ended"]:
                            break
                        await run_beat(act, i)
                await send_end()
            except Exception as error:
                run.error = run.error or f"bridge: {type(error).__name__}: {error}"
                terminate({"type": "bridge_failure", "error": run.error})
            finally:
                state["ended"] = True
                try:
                    if caller.live and caller_ready.is_set() and not caller_closed.is_set():
                        try:
                            async with asyncio.timeout(LIVE_CLOSE_TIMEOUT):
                                await send_b({"type": "session.close"})
                                await caller_closed.wait()
                        except TimeoutError, websockets.ConnectionClosed:
                            run.error = run.error or "GPT-Live final usage was not confirmed"
                finally:
                    for task in children:
                        task.cancel()
                    await asyncio.gather(*children, return_exceptions=True)
    except TimeoutError:
        run.error = run.error or "bridge/setup timed out"
        terminate({"type": "timeout", "reason": "bridge_or_setup"})
    except Exception as error:
        run.error = run.error or f"{type(error).__name__}: {error}"
        terminate({"type": "bridge_failure", "error": f"{type(error).__name__}: {error}"})

    if caller.turned:
        if caller_text:
            run.events.append(
                {
                    "type": "caller_transcript_partial",
                    "text": caller_text.decode(errors="ignore"),
                    "at": time.monotonic(),
                }
            )
    else:
        run.caller_usd = 0.0 if run.caller_usage else None
        for raw_usage in run.caller_usage:
            run.caller_usd = add_caller_cost(run.caller_usd, caller_usd(caller_usage(raw_usage)))
        if isinstance(caller, RealtimeCaller) and caller.elevenlabs:
            ids = {
                event["session"]["id"]
                for event in run.caller_events
                if event.get("type") == "session.created" and (event.get("session") or {}).get("id")
            }
            if len(ids) == 1:
                try:
                    run.caller_billing = await elevenlabs_billing(ids.pop())
                except Exception as error:
                    run.events.append({"type": "caller_billing_error", "error": f"{type(error).__name__}: {error}"})
            run.caller_usd = elevenlabs_cost(run.caller_billing)
        elif caller.live:
            run.caller_voice_usd = live_caller_cost(
                [event for event in run.caller_events if event["type"] != "response.event"]
            )
            run.caller_coach_usd = live_coach_cost(run.caller_events) if caller.coach == CallerCoach.MANAGED else 0.0
            run.caller_usd = add_caller_cost(run.caller_voice_usd, run.caller_coach_usd)
            run.transcript_events.extend(live_transcript_events(run.caller_events))
            run.transcript_events.sort(key=lambda event: event["at"])
    run.overlap_s = score_emission_overlap(rec_a, rec_c)
    run.caller_audio_pcm = bytes(caller_recording)
    run.assistant_audio_pcm = bytes(assistant_recording)
    run.conv = conversation_result(run, tools, tool_args, notices)
    return run


def conversation_result(run: BridgeRun, tools: list[str], tool_args: dict[str, str], notices: list[str]) -> ConvResult:
    lines = [
        event
        for event in fold_transcript_events(run.transcript_events)
        if event.get("speaker") in ("assistant", "caller")
    ]
    paragraphs: list[list[str]] = []
    for line in lines:
        if line.get("fragment") and paragraphs and paragraphs[-1][0] == "caller":
            paragraphs[-1][1] += line["text"]
        elif line.get("text"):
            paragraphs.append([line["speaker"], line["text"]])
    terminals = [event for event in run.events if event.get("type") == "server_end"]
    terminal = terminals[0].get("frame") if len(terminals) == 1 else None
    terminal = terminal if isinstance(terminal, dict) else {}
    terminal_at = terminals[0].get("at") if len(terminals) == 1 else None
    observed = (
        sorted(
            [
                event
                for event in run.transcript_events
                if isinstance(event.get("at"), (int, float)) and event["at"] < terminal_at
            ],
            key=lambda event: event["at"],
        )
        if isinstance(terminal_at, (int, float))
        else []
    )
    return ConvResult(
        dialogue="\n".join(f"{speaker}: {text}" for speaker, text in paragraphs),
        assistant_text=" ".join(line["text"] for line in lines if line["speaker"] == "assistant"),
        tools=tools,
        tool_args=tool_args,
        notices=notices,
        audio_bytes=run.conv.audio_bytes,
        end_reason=terminal.get("reason") if terminal.get("type") == "call_ended" else None,
        error=run.error,
        server_turns=server_turns_before_end(observed),
    )
