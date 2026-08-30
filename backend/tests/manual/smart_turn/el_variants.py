import argparse
import asyncio
import json
import os
import time
import urllib.error
import urllib.request
import wave
from io import BytesIO
from pathlib import Path

import numpy as np

from src.ai.eou.detector import EndOfUtteranceDetector

from .audio import degrade_via_8k
from .ru_corpus import SAMPLE_RATE, manifest_path

VOICES = {
    "george": "JBFqnCBsd6RMkjVDRZzb",
    "sarah": "EXAVITQu4vr4xnSDxMaL",
    "alice": "Xb7hH8MSUJpSbSDYk0k2",
    "charlie": "IKne3meq5aSn9XLyUdCD",
}
BUILD_CONCURRENCY = 3
BUILD_RETRIES = 5
STS_URL = "https://api.elevenlabs.io/v1/speech-to-speech/{voice_id}?output_format=pcm_16000"
LEAD_SAMPLES = int(SAMPLE_RATE * 0.1)


def to_wav_bytes(clip: np.ndarray) -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes((np.clip(clip, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())
    return buffer.getvalue()


def transform(clip: np.ndarray, voice_id: str, api_key: str) -> np.ndarray:
    boundary = "eouprobe"
    wav = to_wav_bytes(clip)
    parts = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="model_id"\r\n\r\neleven_multilingual_sts_v2\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="clip.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode()
    body = parts + wav + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        STS_URL.format(voice_id=voice_id),
        data=body,
        headers={"xi-api-key": api_key, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    for attempt in range(BUILD_RETRIES):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                pcm = response.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == BUILD_RETRIES - 1:
                raise
            time.sleep(2 * (attempt + 1))
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def score(detector: EndOfUtteranceDetector, clip: np.ndarray) -> float:
    with_lead = np.concatenate([clip, np.zeros(LEAD_SAMPLES, dtype=np.float32)])
    return detector.decide(degrade_via_8k(with_lead), 0.5).probability


def auc(pairs: list[tuple[float, bool]]) -> float:
    pos = [p for p, complete in pairs if complete]
    neg = [p for p, complete in pairs if not complete]
    return sum(1 for a in pos for b in neg if a > b) / max(1, len(pos) * len(neg))


def report(tag: str, pairs: list[tuple[float, bool]]) -> None:
    pos = [p for p, complete in pairs if complete]
    neg = [p for p, complete in pairs if not complete]
    print(
        f"{tag:14} n={len(pairs):3}  meanP complete={np.mean(pos):.2f}  mid-phrase={np.mean(neg):.2f}  AUC={auc(pairs):.3f}"
    )


async def build_variant(semaphore, source, cache_dir, out_dir, name, voice_id, api_key) -> dict | None:
    stem = source["file"].removesuffix(".npy")
    recording = stem.split("-")[0]
    label = "complete" if source["complete"] else "partial"
    out_name = f"{recording}-{name}{stem.removeprefix(recording)}.npy"
    target = out_dir / out_name
    row = {"file": out_name, "complete": source["complete"], "seconds": source["seconds"]}
    if target.exists():
        return row
    clip = np.load(cache_dir / source["file"])
    async with semaphore:
        try:
            variant = await asyncio.to_thread(transform, clip, voice_id, api_key)
        except Exception as exc:
            print(f"  skip {out_name}: {exc}", flush=True)
            return None
    drift = len(variant) / max(1, len(clip))
    if not 0.97 <= drift <= 1.03:
        print(f"  skip {out_name}: duration drift {drift:.3f} would invalidate the {label} label", flush=True)
        return None
    np.save(target, variant)
    return row


async def build_corpus(cache_dir: Path, out_dir: Path, api_key: str) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path(cache_dir).read_text())
    semaphore = asyncio.Semaphore(BUILD_CONCURRENCY)
    jobs = [
        build_variant(semaphore, source, cache_dir, out_dir, name, voice_id, api_key)
        for source in manifest
        for name, voice_id in VOICES.items()
    ]
    print(f"multiplying {len(manifest)} clips x {len(VOICES)} voices = {len(jobs)} variants", flush=True)
    done = 0
    rows = []
    for chunk_start in range(0, len(jobs), 200):
        chunk = await asyncio.gather(*jobs[chunk_start : chunk_start + 200])
        rows.extend(row for row in chunk if row)
        done += len(chunk)
        print(f"  {done}/{len(jobs)} done, {len(rows)} kept", flush=True)
    manifest_path(out_dir).write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    complete = sum(1 for r in rows if r["complete"])
    print(f"\n{len(rows)} variants: {complete} complete / {len(rows) - complete} partial -> {out_dir}")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description="Do EOU labels survive an ElevenLabs voice change?")
    parser.add_argument("--cache-dir", type=Path, required=True, help="a built ru_corpus cache")
    parser.add_argument("--cap", type=int, default=12, help="source clips (each is transformed per voice)")
    parser.add_argument("--out-dir", type=Path, default=None, help="build a multiplied corpus instead of probing")
    args = parser.parse_args()
    api_key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not api_key:
        raise SystemExit("Set ELEVENLABS_API_KEY")

    if args.out_dir:
        return await build_corpus(args.cache_dir, args.out_dir, api_key)

    detector = EndOfUtteranceDetector(os.environ.get("EOU_MODEL_PATH", "/usr/local/share/alloya/smart-turn-v3.2.onnx"))
    manifest = json.loads(manifest_path(args.cache_dir).read_text())
    complete = [row for row in manifest if row["complete"] and row["seconds"] > 2][: args.cap // 2]
    partial = [row for row in manifest if not row["complete"] and row["seconds"] > 1.5][: args.cap // 2]

    originals, transformed, drift = [], [], []
    for row in complete + partial:
        clip = np.load(args.cache_dir / row["file"])
        originals.append((score(detector, clip), row["complete"]))
        for name, voice_id in VOICES.items():
            variant = await asyncio.to_thread(transform, clip, voice_id, api_key)
            drift.append(len(variant) / len(clip))
            transformed.append((score(detector, variant), row["complete"]))
            print(f"  {row['file'][:44]} -> {name}", flush=True)

    print()
    report("original", originals)
    report("voice-changed", transformed)
    print(
        f"duration ratio transformed/original: median {np.median(drift):.3f}  range {min(drift):.2f}-{max(drift):.2f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
