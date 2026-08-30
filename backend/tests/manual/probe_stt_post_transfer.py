import asyncio
import time

from tests.manual._speechkit_probe import CALLER_LINE, OPERATOR_LINE, SAMPLE_RATE, interleave, to_wav

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.infrastructure.speechkit import TTS_ANSWER_TIMEOUT_SECONDS, get_ai_studio, synthesize_injected_line


def describe(result, label: str) -> None:
    print(f"\n--- {label} ---")
    for tag, channel in result.channels.items():
        print(f"  channel {tag}:")
        for utterance in channel.utterances:
            words = [w for alternatives in utterance.finals for alt in alternatives for w in alt.words]
            print(f"    {utterance.timespan} {' '.join(w.text for w in words)}")
            if words:
                # start_time_ms is what anchors audio_offset_ms for click-to-seek in the player.
                print(f"      first word {words[0].text!r} at {words[0].timespan.start_time_ms}ms")
        refined = getattr(channel, "final_refinement_text", None)
        if refined:
            print(f"    normalised: {refined}")


async def main() -> int:
    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID required")
        return 2

    print("synthesising two legs at 8 kHz via our own TTS...")
    caller = await synthesize_injected_line(
        CALLER_LINE,
        YandexVoiceEnum.ALENA.value,
        "neutral",
        SAMPLE_RATE,
        TTS_ANSWER_TIMEOUT_SECONDS,
    )
    operator = await synthesize_injected_line(
        OPERATOR_LINE,
        YandexVoiceEnum.ERMIL.value,
        "neutral",
        SAMPLE_RATE,
        TTS_ANSWER_TIMEOUT_SECONDS,
    )
    seconds = len(caller) / 2 / SAMPLE_RATE + len(operator) / 2 / SAMPLE_RATE
    print(f"  caller {len(caller)}B, operator {len(operator)}B  (~{seconds:.1f}s of speech)")

    stt = get_ai_studio().speechkit.speech_to_text(
        audio_format="wav",
        language_codes=["ru-RU"],
        text_normalization=True,
    )

    mono = to_wav(caller, channels=1, rate=SAMPLE_RATE)
    started = time.monotonic()
    try:
        result = await stt.run(mono, timeout=120)
        print(f"\n[1] run(bytes) mono — OK in {time.monotonic() - started:.1f}s")
        describe(result, "run() mono")
    except Exception as e:
        print(f"\n[1] run(bytes) mono — FAILED: {type(e).__name__}: {str(e)[:300]}")

    stereo = to_wav(interleave(caller, operator), channels=2, rate=SAMPLE_RATE)
    started = time.monotonic()
    try:
        operation = await stt.run_deferred(stereo, timeout=120)
        print(f"\n[2] run_deferred(bytes) stereo — accepted, NO bucket needed ({type(operation).__name__})")
        result = await operation.wait(timeout=900)
        print(f"    completed in {time.monotonic() - started:.1f}s")
        describe(result, "run_deferred() stereo")
    except Exception as e:
        print(f"\n[2] run_deferred(bytes) stereo — FAILED: {type(e).__name__}: {str(e)[:400]}")

    print("\nsource lines, for comparison:")
    print(f"  caller:   {CALLER_LINE}")
    print(f"  operator: {OPERATOR_LINE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
