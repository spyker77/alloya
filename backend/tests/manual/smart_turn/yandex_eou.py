import argparse
import asyncio
import json
from pathlib import Path

import numpy as np
from yandex_ai_studio_sdk._speechkit.speech_to_text.structures import (
    EndOfUtteranceClassifier,
    EndOfUtteranceSensitivity,
)

from src.infrastructure.speechkit import get_ai_studio

from .ru_corpus import SAMPLE_RATE, manifest_path

TRAILING_SILENCE_MS = 4000
CHUNK_MS = 100
STREAM_TIMEOUT_SECONDS = 60.0


def stt_stream_handle(sensitivity):
    sdk = get_ai_studio()
    return sdk.speechkit.speech_to_text(
        audio_format=sdk.speechkit.AudioFormat.PCM16(SAMPLE_RATE),
        language_codes=["ru-RU"],
        eou_classifier=sensitivity,
    )


def chunks(pcm: bytes) -> list[bytes]:
    step = int(SAMPLE_RATE * CHUNK_MS / 1000) * 2
    return [pcm[offset : offset + step] for offset in range(0, len(pcm), step)]


async def first_eou_ms(pcm: bytes, sensitivity) -> float | None:
    async for event in stt_stream_handle(sensitivity).run_stream(chunks(pcm), timeout=STREAM_TIMEOUT_SECONDS):
        if event.eou_update_ms:
            return float(event.eou_update_ms)
    return None


def with_silence(clip: np.ndarray) -> bytes:
    pcm = (np.clip(clip, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    return pcm + b"\x00" * (int(SAMPLE_RATE * TRAILING_SILENCE_MS / 1000) * 2)


async def score(cache_dir: Path, cap: int, sensitivity) -> None:
    manifest = json.loads(manifest_path(cache_dir).read_text())
    complete = [row for row in manifest if row["complete"]][: cap // 2]
    partial = [row for row in manifest if not row["complete"]][: cap // 2]
    fired = {True: 0, False: 0}
    delays = {True: [], False: []}
    for row in complete + partial:
        label = row["complete"]
        clip = np.load(cache_dir / row["file"])
        speech_ms = len(clip) / SAMPLE_RATE * 1000
        try:
            eou_ms = await first_eou_ms(with_silence(clip), sensitivity)
        except Exception as error:
            print(f"  {row['file']}: {type(error).__name__}: {str(error)[:100]}", flush=True)
            continue
        if eou_ms is not None:
            fired[label] += 1
            delays[label].append(eou_ms - speech_ms)
    total = {True: len(complete), False: len(partial)}
    print(f"\nsensitivity={sensitivity}  n={len(complete)} complete / {len(partial)} partial")
    for label, name in ((True, "complete (should fire)"), (False, "mid-phrase (should NOT fire)")):
        rate = fired[label] / max(1, total[label])
        median = f"{np.median(delays[label]):.0f}ms after last word" if delays[label] else "never fired"
        print(f"  {name:<30} fired {fired[label]}/{total[label]} = {rate:.0%}   {median}")


async def main() -> int:
    parser = argparse.ArgumentParser(description="Score SpeechKit's native EOU classifier on the RU corpus")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--cap", type=int, default=60)
    parser.add_argument("--high", action="store_true", help="HIGH sensitivity instead of the default")
    parser.add_argument("--pause-hint-ms", type=int, default=None, help="max_pause_between_words_hint_ms")
    args = parser.parse_args()
    kwargs = {}
    if args.high:
        kwargs["sensitivity"] = EndOfUtteranceSensitivity.HIGH
    if args.pause_hint_ms is not None:
        kwargs["max_pause_between_words_hint_ms"] = args.pause_hint_ms
    await score(args.cache_dir, args.cap, EndOfUtteranceClassifier(**kwargs) if kwargs else True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
