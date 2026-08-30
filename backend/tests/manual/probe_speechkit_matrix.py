import argparse
import asyncio
import re
import time

from tests.manual._speechkit_probe import CALLER_LINE, OPERATOR_LINE, SAMPLE_RATE, interleave, speech_seconds, to_wav

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.infrastructure.speechkit import TTS_INJECTED_TIMEOUT_SECONDS, get_ai_studio, synthesize_injected_line

PRICING_URL = "https://aistudio.yandex.ru/docs/ru/speechkit/pricing"

SHORT_TEXT = "Одну секунду, уточняю."
LONG_TEXT = (
    "Добрый день! Я записал вас на понедельник, тридцатого числа, на три часа дня. "
    "За сутки до приёма мы отправим напоминание в смс. Если планы изменятся, "
    "перезвоните по этому номеру, и мы подберём другое время."
)

TTS_INCREMENTS = [
    "Добрый день! ",
    "Я записал вас на понедельник, ",
    "тридцатого числа, на три часа дня. ",
    "За сутки до приёма мы отправим напоминание.",
]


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


def tts_handle(sample_rate: int | None):
    sk = get_ai_studio().speechkit
    audio_format = sk.AudioFormat.PCM16(sample_rate) if sample_rate else "mp3"
    return sk.text_to_speech(
        voice=YandexVoiceEnum.ALENA.value,
        role="neutral",
        audio_format=audio_format,
        loudness_normalization="lufs",
    )


async def tts_oneshot(text: str) -> tuple[float, float, int, bytes]:
    started = time.monotonic()
    result = await tts_handle(SAMPLE_RATE).run(text, timeout=60)
    elapsed = time.monotonic() - started
    return elapsed, elapsed, 1, result.data


async def tts_server_stream(text: str) -> tuple[float, float, int, bytes]:
    started = time.monotonic()
    first: float | None = None
    chunks = 0
    audio = b""
    async for part in tts_handle(SAMPLE_RATE).run_stream(text, timeout=60):
        data = getattr(part, "data", b"") or b""
        if data and first is None:
            first = time.monotonic() - started
        chunks += 1
        audio += data
    total = time.monotonic() - started
    return (first if first is not None else total), total, chunks, audio


async def tts_bistream(text: str) -> tuple[float, float, int, bytes]:
    stream = tts_handle(SAMPLE_RATE).create_bistream(timeout=120)
    started = time.monotonic()
    first: float | None = None
    chunks = 0
    audio = b""

    async def reader() -> None:
        nonlocal first, chunks, audio
        async for part in stream:
            data = getattr(part, "data", b"") or b""
            if data and first is None:
                first = time.monotonic() - started
            chunks += 1
            audio += data

    reading = asyncio.create_task(reader())
    for piece in sentences(text):
        await stream.write(piece)
    await stream.done_writing()
    await reading
    total = time.monotonic() - started
    return (first if first is not None else total), total, chunks, audio


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p + " " for p in parts if p]


def median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


async def measure_tts(runner, text: str, label: str, note: str, repeats: int) -> dict:
    firsts, totals, chunks, audio = [], [], 0, b""
    for _ in range(repeats):
        first, total, count, data = await runner(text)
        firsts.append(first)
        totals.append(total)
        chunks, audio = count, data
    return {
        "approach": label,
        "first_audio_s": median(firsts),
        "first_spread": f"{min(firsts):.2f}-{max(firsts):.2f}",
        "total_s": median(totals),
        "chunks": chunks,
        "audio_s": speech_seconds(audio),
        "note": note,
    }


async def run_tts_lane(repeats: int) -> list[dict]:
    print("\n=== LANE A — TTS: how soon does the caller hear the first byte? ===")
    print("warming the gRPC channel (the first call pays connection setup and would flatter whoever runs first)")
    await tts_handle(SAMPLE_RATE).run(SHORT_TEXT, timeout=60)
    print(f"one text for all three approaches ({len(LONG_TEXT)} chars, {len(sentences(LONG_TEXT))} sentences),")
    print(f"median of {repeats} runs each\n")

    plan = [
        (tts_oneshot, "run() one-shot", "nothing to play until it all arrives"),
        (tts_server_stream, "run_stream() server-stream", "one RPC, chunks as the service emits them"),
        (tts_bistream, "create_bistream() incremental", "text written sentence by sentence, as an LLM would"),
    ]
    rows = []
    for runner, label, note in plan:
        try:
            rows.append(await measure_tts(runner, LONG_TEXT, label, note, repeats))
        except Exception as e:
            rows.append({"approach": label, "error": f"{type(e).__name__}: {str(e)[:180]}"})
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
        YandexVoiceEnum.ALENA.value,
        "neutral",
        SAMPLE_RATE,
        TTS_INJECTED_TIMEOUT_SECONDS,
    )
    operator = await synthesize_injected_line(
        OPERATOR_LINE,
        YandexVoiceEnum.ERMIL.value,
        "neutral",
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
    print(f"{'approach':<32} {'1st audio':>10} {'spread':>12} {'total':>9} {'chunks':>7} {'audio':>8}  note")
    print("-" * 118)
    for row in rows:
        if "error" in row:
            print(f"{row['approach']:<32} {'FAILED':>10}  {row['error']}")
            continue
        print(
            f"{row['approach']:<32} {row['first_audio_s']:>9.2f}s {row['first_spread']:>12} "
            f"{row['total_s']:>8.2f}s {row['chunks']:>7} {row['audio_s']:>7.1f}s  {row['note']}"
        )

    good = [r for r in rows if "error" not in r]
    progressive = [r for r in good if r["chunks"] > 1]
    oneshot = [r for r in good if r["chunks"] == 1]
    print()
    for row in oneshot:
        print(f"{row['approach']}: {row['chunks']} chunk for {row['audio_s']:.1f}s of audio — NOT progressive.")
    if not progressive:
        print("\nVERDICT: nothing streams. AGENTS.md's cascade verdict stands, now confirmed on gRPC too.")
        return
    best = min(progressive, key=lambda r: r["first_audio_s"])
    print(
        f"\nVERDICT: only {best['approach']} is progressive "
        f"({best['chunks']} chunks, first at {best['first_audio_s']:.2f}s)."
    )
    if oneshot:
        baseline = min(oneshot, key=lambda r: r["total_s"])
        print(
            f"         Same text one-shot: {baseline['total_s']:.2f}s before ANY audio exists "
            f"→ {baseline['total_s'] - best['first_audio_s']:.2f}s of dead air removed."
        )
    print("         So 'utteranceSynthesis does not stream' is still true — but the SDK exposes a")
    print("         SEPARATE streaming-synthesis API that AGENTS.md's HTTP-era measurement never saw.")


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
    parser.add_argument("--lane", choices=["tts", "stt", "roles", "all"], default="all")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID required")
        return 2

    if args.lane in ("tts", "all"):
        print_tts(await run_tts_lane(args.repeats))
    if args.lane in ("stt", "all"):
        print_stt(await run_stt_lane())
    if args.lane in ("roles", "all"):
        await run_roles_lane()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
