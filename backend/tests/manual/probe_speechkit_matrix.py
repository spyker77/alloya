import argparse
import asyncio
import hashlib
import json
import re
import time
from enum import StrEnum
from pathlib import Path

from yandex.cloud.ai.tts.v3 import tts_pb2
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.infrastructure.speechkit import (
    TTS_INJECTED_TIMEOUT_SECONDS,
    close_speechkit_channels,
    get_ai_studio,
    speechkit_channel,
    synthesize_injected_line,
)
from tests.manual._cascade_bank import HANDLER_CASES, HandlerArm, run_handler_lane
from tests.manual._grounded_chain import GROUNDED_CASES, GroundedArm, GroundedPolicy, run_grounded_lane
from tests.manual._retrieval_contract import CONTRACT_ARMS, CONTRACT_CASES, run_retrieval_contract
from tests.manual._speech_chain import run_chain_lane
from tests.manual._speechkit_probe import CALLER_LINE, OPERATOR_LINE, SAMPLE_RATE, interleave, speech_seconds, to_wav

PRICING_URL = "https://aistudio.yandex.ru/docs/ru/speechkit/pricing"

SHORT_TEXT = "Одну секунду, уточняю."
LONG_TEXT = (
    "Добрый день! Я записал вас на понедельник, тридцатого числа, на три часа дня. "
    "За сутки до приёма мы отправим напоминание в смс. Если планы изменятся, "
    "перезвоните по этому номеру, и мы подберём другое время."
)

TTS_INPUT_GAP_SECONDS = 0.75
TTS_PROBE_TIMEOUT_SECONDS = 20


class TtsMode(StrEnum):
    BUFFERED = "buffered"
    STREAMED = "streamed"
    INCREMENTAL = "incremental"


def normalize(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    return re.sub(r"[^\w\s]", " ", text).split()


def word_error_rate(reference: str, hypothesis: str) -> float:
    ref, hyp = normalize(reference), normalize(hypothesis)
    if not ref:
        return 0.0
    previous = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        current = [i]
        for j, h in enumerate(hyp, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1] / len(ref)


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p + " " for p in parts if p]


def median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def tts_timing(events: list[dict], sample_rate: int) -> dict:
    audio = [event for event in events if event.get("bytes", 0) > 0]
    inputs = [event["at_s"] for event in events if event["kind"] == "input"]
    if not audio:
        return {"first_audio_s": None, "last_audio_s": None, "before_last_input": False, "underflow_s": None}
    ready = audio[0]["at_s"]
    underflow = 0.0
    for event in audio:
        underflow += max(0, event["at_s"] - ready)
        ready = max(ready, event["at_s"]) + event["bytes"] / (sample_rate * 2)
    return {
        "first_audio_s": audio[0]["at_s"],
        "last_audio_s": audio[-1]["at_s"],
        "before_last_input": bool(inputs and audio[0]["at_s"] < max(inputs)),
        "underflow_s": underflow,
    }


async def measure_tts(mode: TtsMode, text: str, voice: str, role: str, sample_rate: int) -> tuple[dict, bytes]:
    started = time.monotonic()
    events = []
    chunks = []
    audio_format = tts_pb2.AudioFormatOptions(
        raw_audio=tts_pb2.RawAudio(audio_encoding=tts_pb2.RawAudio.LINEAR16_PCM, sample_rate_hertz=sample_rate)
    )
    metadata = (
        ("authorization", f"Api-Key {CONFIG.YANDEX_API_KEY}"),
        ("x-folder-id", CONFIG.YANDEX_FOLDER_ID),
        ("x-data-logging-enabled", "false"),
    )
    stub = SynthesizerStub(speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT))

    async def requests():
        yield tts_pb2.StreamSynthesisRequest(
            options=tts_pb2.SynthesisOptions(
                model="livetts",
                voice=voice,
                role=role,
                output_audio_spec=audio_format,
                loudness_normalization_type=tts_pb2.LUFS,
            )
        )
        parts = sentences(text) if mode is TtsMode.INCREMENTAL else [text]
        for index, part in enumerate(parts):
            if index:
                await asyncio.sleep(TTS_INPUT_GAP_SECONDS)
            events.append({"kind": "input", "at_s": time.monotonic() - started, "text": part})
            yield tts_pb2.StreamSynthesisRequest(synthesis_input=tts_pb2.SynthesisInput(text=part))
            if mode is TtsMode.INCREMENTAL:
                yield tts_pb2.StreamSynthesisRequest(force_synthesis=tts_pb2.ForceSynthesisEvent())

    if mode is TtsMode.BUFFERED:
        events.append({"kind": "input", "at_s": time.monotonic() - started, "text": text})
        call = stub.UtteranceSynthesis(
            tts_pb2.UtteranceSynthesisRequest(
                model="livetts",
                text=text,
                hints=[tts_pb2.Hints(voice=voice), tts_pb2.Hints(role=role)],
                output_audio_spec=audio_format,
                loudness_normalization_type=tts_pb2.UtteranceSynthesisRequest.LUFS,
                unsafe_mode=True,
            ),
            metadata=metadata,
            timeout=TTS_PROBE_TIMEOUT_SECONDS,
        )
    elif mode in (TtsMode.STREAMED, TtsMode.INCREMENTAL):
        call = stub.StreamSynthesis(requests(), metadata=metadata, timeout=TTS_PROBE_TIMEOUT_SECONDS)
    else:
        raise ValueError(f"Unknown synthesis mode: {mode}")
    error = None
    try:
        async for part in call:
            chunks.append(part.audio_chunk.data)
            events.append(
                {
                    "kind": "audio",
                    "at_s": time.monotonic() - started,
                    "bytes": len(part.audio_chunk.data),
                    "text": part.text_chunk.text,
                    "start_ms": part.start_ms,
                    "length_ms": part.length_ms,
                    "words": [
                        {"word": word.word, "start_ms": word.start_ms, "length_ms": word.length_ms}
                        for word in part.word_timings
                    ],
                }
            )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        call.cancel()
    audio = b"".join(chunks)
    row = {
        "mode": mode,
        "voice": voice,
        "role": role,
        "sample_rate": sample_rate,
        "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "pcm_sha256": hashlib.sha256(audio).hexdigest(),
        "total_s": time.monotonic() - started,
        "audio_s": len(audio) / (sample_rate * 2),
        "events": events,
        "error": error or (None if audio else "No audio returned"),
        **tts_timing(events, sample_rate),
    }
    return row, audio


async def run_tts_lane(repeats: int, voice: str, role: str, sample_rates: list[int], output: Path | None) -> list[dict]:
    print("\n=== LANE A — TTS: received PCM, not caller-heard latency ===")
    print("Warming only the shared transport; every synthesis attempt remains in the results.")
    async with asyncio.timeout(TTS_PROBE_TIMEOUT_SECONDS):
        await speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT).channel_ready()
    if output is not None:
        output.mkdir(parents=True, exist_ok=False)
    rows = []
    modes = list(TtsMode)
    for repeat in range(repeats):
        for sample_rate in sample_rates:
            for mode in modes[repeat % len(modes) :] + modes[: repeat % len(modes)]:
                row, audio = await measure_tts(mode, LONG_TEXT, voice, role, sample_rate)
                row["repeat"] = repeat + 1
                rows.append(row)
                if output is not None:
                    stem = f"{repeat + 1}-{sample_rate}-{mode}"
                    (output / f"{stem}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2))
                    (output / f"{stem}.wav").write_bytes(to_wav(audio, 1, sample_rate))
                print(json.dumps({key: value for key, value in row.items() if key != "events"}), flush=True)
    return rows


def stt_handle(model: str | None):
    kwargs = {"audio_format": "wav", "language_codes": ["ru-RU"], "text_normalization": True}
    if model:
        kwargs["model"] = model
    return get_ai_studio().speechkit.speech_to_text(**kwargs)


def channel_text(result) -> dict[str, str]:
    out = {}
    for tag, channel in result.channels.items():
        words = []
        for utterance in channel.utterances:
            for alternatives in utterance.finals:
                for alt in alternatives:
                    words.extend(w.text for w in alt.words)
        out[tag] = " ".join(words)
    return out


async def stt_sync_mono(mono_wav: bytes) -> dict:
    started = time.monotonic()
    result = await stt_handle(None).run(mono_wav, timeout=180)
    elapsed = time.monotonic() - started
    text = " ".join(channel_text(result).values())
    return {
        "approach": "run() mono (sync tier)",
        "latency_s": elapsed,
        "wer": word_error_rate(CALLER_LINE, text),
        "channels": 1,
        "note": "mono only -> two legs need TWO sessions",
        "text": text,
    }


async def stt_deferred(stereo_wav: bytes, model: str | None, label: str) -> dict:
    started = time.monotonic()
    operation = await stt_handle(model).run_deferred(stereo_wav, timeout=180)
    result = await operation.wait(timeout=1800)
    elapsed = time.monotonic() - started
    per_channel = channel_text(result)
    caller = per_channel.get("0", "")
    operator = per_channel.get("1", "")
    return {
        "approach": label,
        "latency_s": elapsed,
        "wer": (word_error_rate(CALLER_LINE, caller) + word_error_rate(OPERATOR_LINE, operator)) / 2,
        "channels": len(per_channel),
        "note": "stereo billed as one stream",
        "text": f"[0] {caller}  |  [1] {operator}",
    }


async def stt_bistream(mono_pcm: bytes) -> dict:
    sk = get_ai_studio().speechkit
    handle = sk.speech_to_text(
        audio_format=sk.AudioFormat.PCM16(SAMPLE_RATE),
        language_codes=["ru-RU"],
        text_normalization=True,
    )
    stream = handle.create_bistream(timeout=180)
    started = time.monotonic()
    first: float | None = None
    events = 0
    text = ""

    async def reader() -> None:
        nonlocal first, events, text
        async for event in stream:
            events += 1
            if first is None:
                first = time.monotonic() - started
            for attr in ("text", "final_text", "alternatives"):
                value = getattr(event, attr, None)
                if isinstance(value, str) and value:
                    text = value

    reading = asyncio.create_task(reader())
    frame = SAMPLE_RATE // 10 * 2
    for offset in range(0, len(mono_pcm), frame):
        await stream.write(mono_pcm[offset : offset + frame])
        await asyncio.sleep(0.1)
    fed_at = time.monotonic() - started
    await stream.done_writing()
    await reading
    total = time.monotonic() - started
    return {
        "approach": "create_bistream() streaming",
        "latency_s": total,
        "wer": word_error_rate(CALLER_LINE, text) if text else float("nan"),
        "channels": 1,
        "note": f"1st partial {first:.2f}s; final {total - fed_at:.2f}s AFTER speech ends ({events} events)",
        "text": text,
        "endpoint_lag_s": total - fed_at,
    }


async def run_stt_lane() -> list[dict]:
    print("\n=== LANE B — STT: which recognition tier for the post-transfer transcript? ===")
    print("synthesising ground truth at 8 kHz via our own TTS...")
    caller = await synthesize_injected_line(
        CALLER_LINE,
        YandexVoiceEnum.IRINA.value,
        "neutral",
        SAMPLE_RATE,
        TTS_INJECTED_TIMEOUT_SECONDS,
    )
    operator = await synthesize_injected_line(
        OPERATOR_LINE,
        YandexVoiceEnum.VASILY.value,
        "support",
        SAMPLE_RATE,
        TTS_INJECTED_TIMEOUT_SECONDS,
    )
    print(f"  caller {speech_seconds(caller):.1f}s, operator {speech_seconds(operator):.1f}s")

    mono_wav = to_wav(caller, 1, SAMPLE_RATE)
    stereo_wav = to_wav(interleave(caller, operator), 2, SAMPLE_RATE)

    attempts = [
        ("sync mono", stt_sync_mono(mono_wav)),
        ("async standard", stt_deferred(stereo_wav, None, "run_deferred() stereo (async standard)")),
        ("deferred-general", stt_deferred(stereo_wav, "deferred-general", "run_deferred() stereo (deferred-general)")),
        ("streaming", stt_bistream(caller)),
    ]
    rows = []
    for label, coro in attempts:
        try:
            rows.append(await coro)
        except Exception as e:
            rows.append({"approach": label, "error": f"{type(e).__name__}: {str(e)[:200]}"})
    return rows


def print_tts(rows: list[dict]) -> None:
    for sample_rate in sorted({row["sample_rate"] for row in rows}):
        for mode in TtsMode:
            attempts = [row for row in rows if row["mode"] is mode and row["sample_rate"] == sample_rate]
            good = [row for row in attempts if row["error"] is None]
            first = f"{median([row['first_audio_s'] for row in good]):.3f}s" if good else "n/a"
            early = sum(row["before_last_input"] for row in good)
            print(
                f"{sample_rate} Hz {mode}: {len(good)}/{len(attempts)} complete; first PCM {first}; before final input {early}/{len(attempts)}"
            )
    print("Chunk count alone cannot establish progressivity. Inspect input/audio timestamps, word timings and WAVs.")
    print("No full-handler, PSTN, grounding or rollout verdict follows from this synthesis-only probe.")


def print_stt(rows: list[dict]) -> None:
    print(f"\n{'approach':<44} {'latency':>9} {'WER':>7} {'ch':>4}  note")
    print("-" * 104)
    for row in rows:
        if "error" in row:
            print(f"{row['approach']:<44} {'FAILED':>9}  {row['error']}")
            continue
        print(f"{row['approach']:<44} {row['latency_s']:>8.1f}s {row['wer']:>6.1%} {row['channels']:>4}  {row['note']}")
    print("\ntranscripts:")
    for row in rows:
        if "text" in row:
            print(f"  {row['approach']}: {row['text'][:150]}")
    print(f"\nground truth:\n  caller:   {CALLER_LINE}\n  operator: {OPERATOR_LINE}")
    print(f"\nprices are per-tier, see {PRICING_URL} — accuracy above decides whether the cheap tier is usable.")


ROLE_PAIRS = [
    ("filipp", None),
    ("filipp", "neutral"),
    ("alena", "neutral"),
    ("alena", "whisper"),
]


async def run_roles_lane() -> None:
    print("\n=== LANE C — roles: does Yandex reject unsupported voice/role pairs outright? ===")
    sk = get_ai_studio().speechkit
    for voice, role in ROLE_PAIRS:
        handle = sk.text_to_speech(voice=voice, role=role, audio_format="mp3", loudness_normalization="lufs")
        try:
            result = await handle.run(SHORT_TEXT, timeout=30)
            print(f"  voice={voice:8} role={role!s:8} -> OK ({len(result.data)}B)")
        except Exception as e:
            print(f"  voice={voice:8} role={role!s:8} -> REJECTED: {str(e)[:100]}")
    print("verdict feeds tests/manual/PROVIDER_FACTS.md — a role the voice does not support is an ERROR, not ignored.")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lane",
        choices=[
            "tts",
            "stt",
            "roles",
            "chain",
            "grounded-chain",
            "retrieval-contract",
            "handler-chain",
            "all",
        ],
        default="all",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--voice",
        choices=[voice.value for voice in YandexVoiceEnum],
        default=YandexVoiceEnum.IRINA.value,
    )
    parser.add_argument("--role", default="neutral")
    parser.add_argument("--sample-rates", type=int, nargs="+", default=[8000, 24000])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--handler-cases", choices=[case.name for case in HANDLER_CASES], nargs="+")
    parser.add_argument(
        "--handler-arms",
        type=HandlerArm,
        choices=list(HandlerArm),
        nargs="+",
        default=[HandlerArm.CASCADE],
    )
    parser.add_argument(
        "--grounded-arms", type=GroundedArm, choices=list(GroundedArm), nargs="+", default=list(GroundedArm)
    )
    parser.add_argument(
        "--grounded-policy", type=GroundedPolicy, choices=list(GroundedPolicy), default=GroundedPolicy.CURRENT
    )
    parser.add_argument("--grounded-cases", choices=[case.name for case in GROUNDED_CASES], nargs="+")
    parser.add_argument(
        "--contract-cases",
        choices=[case[0] for case in CONTRACT_CASES],
        nargs="+",
        default=[case[0] for case in CONTRACT_CASES],
    )
    parser.add_argument(
        "--contract-policies",
        type=GroundedPolicy,
        choices=list(GroundedPolicy),
        nargs="+",
        default=[GroundedPolicy.CURRENT, GroundedPolicy.CONVERSATION_ONLY],
    )
    args = parser.parse_args()
    if args.repeats < 1 or any(rate <= 0 for rate in args.sample_rates):
        parser.error("Repeats and sample rates must be positive")
    if args.lane in {"chain", "grounded-chain", "retrieval-contract", "handler-chain"} and args.output is None:
        parser.error("The chain comparison requires --output pointing to a new directory")
    if args.lane == "retrieval-contract" and args.reference is None:
        parser.error("Text contracts require --reference pointing to the retained run")

    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID required")
        return 2

    failed = False
    try:
        if args.lane == "handler-chain":
            cases = [case for case in HANDLER_CASES if args.handler_cases is None or case.name in args.handler_cases]
            rows = await run_handler_lane(args.output, args.repeats, cases, args.handler_arms, args.reference)
            return int(
                not rows
                or any(row["error"] or not row.get("checks") or not all(row["checks"].values()) for row in rows)
            )
        if args.lane == "retrieval-contract":
            rows = await run_retrieval_contract(
                args.reference,
                args.output,
                args.repeats,
                args.contract_cases,
                [arm for arm in args.grounded_arms if arm in CONTRACT_ARMS],
                args.contract_policies,
            )
            return int(
                not rows
                or any(row["error"] or not row.get("checks") or not all(row["checks"].values()) for row in rows)
            )
        if args.lane == "grounded-chain":
            cases = [case for case in GROUNDED_CASES if args.grounded_cases is None or case.name in args.grounded_cases]
            rows = await run_grounded_lane(
                args.repeats, args.voice, args.role, args.output, args.grounded_arms, args.grounded_policy, cases
            )
            return int(
                not rows
                or any(row["error"] or not row.get("checks") or not all(row["checks"].values()) for row in rows)
            )
        if args.lane == "chain":
            rows = await run_chain_lane(args.repeats, args.voice, args.role, args.output)
            return int(
                not rows
                or any(
                    row["error"] or len(row["turns"]) != 3 or not all(turn.get("passed") for turn in row["turns"])
                    for row in rows
                )
            )
        if args.lane in ("tts", "all"):
            rows = await run_tts_lane(args.repeats, args.voice, args.role, args.sample_rates, args.output)
            print_tts(rows)
            failed |= any(row["error"] for row in rows)
        if args.lane in ("stt", "all"):
            rows = await run_stt_lane()
            print_stt(rows)
            failed |= any("error" in row for row in rows)
        if args.lane in ("roles", "all"):
            await run_roles_lane()
        return int(failed)
    finally:
        await close_speechkit_channels()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
