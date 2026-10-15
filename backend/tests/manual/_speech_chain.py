import asyncio
import base64
import contextlib
import hashlib
import json
import math
import time
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from yandex.cloud.ai.tts.v3 import tts_pb2
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub

from src.ai.models import VOICE_ANSWER_MODEL
from src.ai.prompt_assembler import with_tool_capabilities
from src.config import CONFIG
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, parse_completion
from src.handlers.call_helpers.response_output import extract_response_text
from src.infrastructure.speechkit import speechkit_channel
from src.infrastructure.transcription import RecognitionModeEnum, get_speech_transcriber
from src.infrastructure.yandex import get_yandex_provider

from ._agent_model import BASELINE_AGENT_MODEL
from ._provider_socket import (
    BASELINE_REALTIME_MODEL,
    RATE,
    build_yandex_session_update,
    open_session,
    recv_loop,
    send,
    stream,
    trim_trailing_silence,
)
from ._speechkit_probe import to_wav
from ._spoken import spoken_amounts
from ._team_scenarios import MEMBERS, SALES, SCENARIOS, TECH
from ._web_call import caller_clip

CHAIN_TIMEOUT_SECONDS = 30
CHAIN_RATE = 24000
CHAIN_FRAME_MS = 40
CHAIN_MAX_CHARS = 2000
CHAIN_CASES = ("threshold_up_9_to_10", "threshold_down_10_to_9")
CHAIN_SPECIALISTS = (SALES, TECH, SALES)
CHAIN_LIMITATION = (
    "Controlled turn boundaries and fixed specialists, no router, action executor, KB retrieval, "
    "production playback, idle microphone, interruption or physical PSTN. Synthetic G.711-degraded input. "
    "This is speech-chain feasibility, not production clearance or an architecture ranking."
)


@dataclass
class ChainCapture:
    started: float
    endpoint: float | None = None
    text: str = ""
    status: CompletionStatusEnum = CompletionStatusEnum.UNKNOWN
    usage: dict = field(default_factory=dict)
    audio: bytearray = field(default_factory=bytearray)
    events: list[dict] = field(default_factory=list)


def frozen_sources() -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted([*Path("src").rglob("*.py"), *Path("tests/manual").glob("*.py")])
    }


def sources_unchanged(frozen: dict[str, str]) -> bool:
    return all(
        Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
        for path, digest in frozen.items()
    )


def chain_prompt(specialist: str) -> str:
    return (
        MEMBERS[specialist][1]
        + " Отвечай кратко и по существу, без нового приветствия. Учитывай последние исправления."
    )


def chain_outcome(case: str, turn: int, text: str) -> bool:
    if turn == 1:
        lowered = text.casefold()
        return any(token in lowered for token in ("vpn", "впн", "ви пи эн")) and "перезапуст" in lowered
    discounted = (case == "threshold_up_9_to_10") == (turn == 2)
    expected = {3200, 32000} if discounted else {3700, 33300}
    amounts = spoken_amounts(text)
    return expected <= amounts and {amount for amount in amounts if amount > 100} == expected


def delivered_timing(events: list[dict], endpoint: float, rate: int) -> dict:
    audio = [row for row in events if row["kind"] == "audio" and row["bytes"]]
    if not audio:
        return {"first_audio_s": None, "estimated_playout_s": None, "underflow_s": None}
    end = audio[0]["at_s"]
    underflow = 0.0
    for row in audio:
        underflow += max(0, row["at_s"] - end)
        end = max(end, row["at_s"]) + row["bytes"] / (rate * 2)
    return {
        "first_audio_s": audio[0]["at_s"] - endpoint,
        "estimated_playout_s": end - endpoint,
        "underflow_s": underflow,
    }


async def recognized_question(pcm: bytes, events: list[dict], started: float) -> tuple[str, float]:
    recognition = get_speech_transcriber().open(CHAIN_RATE, CHAIN_TIMEOUT_SECONDS, RecognitionModeEnum.LIVE)
    finals = []
    endpoint = 0.0

    async def write():
        nonlocal endpoint
        step = CHAIN_RATE * 2 * CHAIN_FRAME_MS // 1000
        for offset in range(0, len(pcm), step):
            await recognition.send(pcm[offset : offset + step])
            await asyncio.sleep(min(step, len(pcm) - offset) / (CHAIN_RATE * 2))
        endpoint = time.monotonic() - started
        events.append({"kind": "endpoint", "at_s": endpoint})
        await recognition.finish()

    async def read():
        async for update in recognition:
            events.append(
                {
                    "kind": "stt_final" if update.is_final else "stt_partial",
                    "at_s": time.monotonic() - started,
                    "text": update.text,
                }
            )
            if update.is_final:
                finals.append(update.text)

    async with asyncio.timeout(CHAIN_TIMEOUT_SECONDS), asyncio.TaskGroup() as tasks:
        tasks.create_task(write())
        tasks.create_task(read())
    if not finals:
        raise ValueError("Streaming recognition returned no final text")
    return " ".join(finals), endpoint


async def cascade_answer(
    model: str,
    prompt: str,
    history: list[dict],
    capture: ChainCapture,
    voice: str,
    role: str,
) -> None:
    texts: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)
    client = get_yandex_provider().client

    async def generate():
        finish_reason = None
        response = await client.chat.completions.create(
            model=f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}/latest",
            messages=[{"role": "system", "content": with_tool_capabilities(prompt, False)}, *history],
            max_tokens=400,
            reasoning_effort="none",
            stream=True,
            stream_options={"include_usage": True},
        )
        async with response:
            async for part in response:
                if part.usage is not None:
                    capture.usage = part.usage.model_dump(mode="json")
                delta = part.choices[0].delta.content if part.choices else None
                if part.choices and part.choices[0].finish_reason is not None:
                    finish_reason = part.choices[0].finish_reason
                if delta:
                    capture.text += delta
                    if len(capture.text) > CHAIN_MAX_CHARS:
                        raise ValueError("Chat output exceeded the probe bound")
                    capture.events.append(
                        {"kind": "chat_delta", "at_s": time.monotonic() - capture.started, "text": delta}
                    )
                    await texts.put(delta)
        if finish_reason != "stop":
            capture.status = CompletionStatusEnum.INCOMPLETE
            raise ValueError(f"Chat stream did not finish its answer: {finish_reason}")
        await texts.put(None)
        capture.events.append({"kind": "chat_done", "at_s": time.monotonic() - capture.started})

    async def requests():
        yield tts_pb2.StreamSynthesisRequest(
            options=tts_pb2.SynthesisOptions(
                model="livetts",
                voice=voice,
                role=role,
                output_audio_spec=tts_pb2.AudioFormatOptions(
                    raw_audio=tts_pb2.RawAudio(
                        audio_encoding=tts_pb2.RawAudio.LINEAR16_PCM,
                        sample_rate_hertz=CHAIN_RATE,
                    )
                ),
                loudness_normalization_type=tts_pb2.LUFS,
            )
        )
        while (text := await texts.get()) is not None:
            yield tts_pb2.StreamSynthesisRequest(synthesis_input=tts_pb2.SynthesisInput(text=text))

    async def synthesize():
        call = SynthesizerStub(speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)).StreamSynthesis(
            requests(),
            metadata=(
                ("authorization", f"Api-Key {CONFIG.YANDEX_API_KEY}"),
                ("x-folder-id", CONFIG.YANDEX_FOLDER_ID),
                ("x-data-logging-enabled", "false"),
            ),
            timeout=CHAIN_TIMEOUT_SECONDS,
        )
        try:
            async for part in call:
                chunk = part.audio_chunk.data
                capture.audio.extend(chunk)
                capture.events.append(
                    {"kind": "audio", "at_s": time.monotonic() - capture.started, "bytes": len(chunk)}
                )
        finally:
            call.cancel()

    async with asyncio.timeout(CHAIN_TIMEOUT_SECONDS), asyncio.TaskGroup() as tasks:
        tasks.create_task(generate())
        tasks.create_task(synthesize())
    capture.status = CompletionStatusEnum.COMPLETED


async def native_answer(
    ws,
    events: list,
    pcm: bytes,
    prompt: str,
    voice: str,
    role: str,
    capture: ChainCapture,
    epoch: float,
) -> None:
    before = len(events)
    await send(ws, build_yandex_session_update(voice, role, prompt, [], None, True))
    try:
        async with asyncio.timeout(CHAIN_TIMEOUT_SECONDS):
            while not any(kind == "session.updated" for _, kind, _ in events[before:]):
                await asyncio.sleep(0.01)
            before = len(events)
            capture.endpoint = await stream(ws, pcm) - capture.started
            await send(ws, {"type": "input_audio_buffer.commit"})
            await send(ws, {"type": "response.create"})
            while not any(kind == "response.done" for _, kind, _ in events[before:]):
                if any(kind == "error" or kind.startswith("!!CLOSED") for _, kind, _ in events[before:]):
                    raise RuntimeError("Realtime provider rejected or closed the request")
                await asyncio.sleep(0.01)
    finally:
        for at, kind, payload in events[before:]:
            stamp = at + epoch - capture.started
            if kind == "response.output_audio.delta":
                chunk = base64.b64decode(payload.get("delta", ""))
                capture.audio.extend(chunk)
                capture.events.append({"kind": "audio", "at_s": stamp, "bytes": len(chunk)})
            else:
                capture.events.append({"kind": kind, "at_s": stamp, "payload": payload})
            if kind == "response.done":
                completion = parse_completion(payload)
                capture.text = extract_response_text(completion.output)
                capture.usage = completion.usage
                capture.status = completion.status


async def run_chain_lane(repeats: int, voice: str, role: str, output: Path) -> list[dict]:
    output.mkdir(parents=True, exist_ok=False)
    scenarios = [scenario for scenario in SCENARIOS if scenario.key in CHAIN_CASES]
    arms = (str(BASELINE_REALTIME_MODEL), BASELINE_AGENT_MODEL, VOICE_ANSWER_MODEL)
    manifest = {
        "started_at": datetime.now(UTC).isoformat(),
        "cases": CHAIN_CASES,
        "arms": arms,
        "repeats": repeats,
        "voice": voice,
        "role": role,
        "limitations": CHAIN_LIMITATION,
        "prompts": {
            specialist: with_tool_capabilities(chain_prompt(specialist), False) for specialist in CHAIN_SPECIALISTS
        },
        "planned_attempts": repeats * len(scenarios) * len(arms),
        "source_sha256": frozen_sources(),
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    clips = {}
    for scenario in scenarios:
        for question in scenario.turns:
            raw = trim_trailing_silence(await asyncio.to_thread(caller_clip, question))
            narrow = ulaw2lin(lin2ulaw(resample_pcm16(raw, RATE, 8000)))
            clips[question] = resample_pcm16(narrow, 8000, CHAIN_RATE)
            digest = hashlib.sha256(clips[question]).hexdigest()
            (output / f"input-{digest}.wav").write_bytes(to_wav(clips[question], 1, CHAIN_RATE))
    rows = []
    for repeat in range(repeats):
        for scenario in scenarios:
            for arm in arms if repeat % 2 == 0 else reversed(arms):
                attempt = {"case": scenario.key, "repeat": repeat, "arm": arm, "turns": [], "error": None}
                rows.append(attempt)
                history = []
                socket_events = []
                ws = reader = None
                stop = asyncio.Event()
                epoch = time.monotonic()
                try:
                    if arm == str(BASELINE_REALTIME_MODEL):
                        ws = await open_session(None)
                        reader = asyncio.create_task(recv_loop(ws, epoch, socket_events, stop))
                        async with asyncio.timeout(CHAIN_TIMEOUT_SECONDS):
                            while not any(kind == "session.updated" for _, kind, _ in socket_events):
                                await asyncio.sleep(0.01)
                    for turn, (question, specialist) in enumerate(zip(scenario.turns, CHAIN_SPECIALISTS, strict=True)):
                        pcm = clips[question]
                        started = time.monotonic()
                        capture = ChainCapture(started)
                        row = {
                            "turn": turn,
                            "question": question,
                            "specialist": specialist,
                            "input_sha256": hashlib.sha256(pcm).hexdigest(),
                            "input_s": len(pcm) / (CHAIN_RATE * 2),
                            "events": capture.events,
                        }
                        attempt["turns"].append(row)
                        prompt = chain_prompt(specialist)
                        try:
                            if ws is None:
                                recognized, capture.endpoint = await recognized_question(pcm, capture.events, started)
                                history.append({"role": "user", "content": recognized})
                                row["recognized"] = recognized
                                await cascade_answer(arm, prompt, history, capture, voice, role)
                                history.append({"role": "assistant", "content": capture.text})
                            else:
                                await native_answer(ws, socket_events, pcm, prompt, voice, role, capture, epoch)
                        finally:
                            timing = delivered_timing(capture.events, capture.endpoint or 0, CHAIN_RATE)
                            row.update(
                                text=capture.text,
                                status=capture.status,
                                usage=capture.usage,
                                endpoint_s=capture.endpoint,
                                audio_bytes=len(capture.audio),
                                **timing,
                            )
                            row["passed"] = (
                                capture.status is CompletionStatusEnum.COMPLETED
                                and bool(capture.audio)
                                and chain_outcome(scenario.key, turn, capture.text)
                            )
                            name = f"{scenario.key}-{repeat}-{arm}-{turn}.wav"
                            (output / name).write_bytes(to_wav(bytes(capture.audio), 1, CHAIN_RATE))
                            row["audio"] = name
                            row["stt_billed_seconds_estimate"] = (
                                math.ceil(row["input_s"] / 15) * 15 if ws is None else 0
                            )
                            row["synthesis_characters"] = len(capture.text) if ws is None else 0
                        print(
                            json.dumps(
                                {
                                    "case": scenario.key,
                                    "repeat": repeat,
                                    "arm": arm,
                                    **{key: value for key, value in row.items() if key != "events"},
                                },
                                ensure_ascii=False,
                            ),
                            flush=True,
                        )
                        if timing["estimated_playout_s"] is not None:
                            await asyncio.sleep(
                                max(0, started + capture.endpoint + timing["estimated_playout_s"] - time.monotonic())
                            )
                except Exception as exc:
                    attempt["error"] = f"{type(exc).__name__}: {exc}"
                    attempt["error_trace"] = traceback.format_exception(exc)
                    print(
                        json.dumps(
                            {"case": scenario.key, "repeat": repeat, "arm": arm, "error": attempt["error"]},
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                finally:
                    stop.set()
                    if reader is not None:
                        with contextlib.suppress(Exception):
                            await reader
                    if ws is not None:
                        await ws.close()
                    (output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    print(CHAIN_LIMITATION)
    return rows
