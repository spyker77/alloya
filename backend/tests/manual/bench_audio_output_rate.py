import argparse
import asyncio
import base64
import json
import statistics
import struct
import sys
import time
import wave
from pathlib import Path

import websockets

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG

# Candidate rates to probe. 22050 is SpeechKit TTS native; everything else
# would be upsampled (cheap) or downsampled (lossy) by Yandex's pipeline.
DEFAULT_RATES = [16000, 22050, 24000, 44100, 48000]
PROMPT_TEXT = "Скажи одно предложение: «Сегодня хорошая погода для прогулки по парку»."
OUT_DIR = Path("/tmp/yandex_audio_rates")
TIMEOUT = 30.0


async def probe_rate(rate: int) -> dict:
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
    url = f"wss://ai.api.cloud.yandex.net/v1/realtime?model={model_uri}"
    headers = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

    audio_chunks: list[bytes] = []
    error_msg: str | None = None
    first_delta_at: float | None = None
    last_delta_at: float | None = None
    connect_at = time.monotonic()

    try:
        async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
            await ws.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {
                            "output_modalities": ["audio"],
                            "audio": {
                                "input": {"format": {"type": "audio/pcm", "rate": 24000}, "turn_detection": None},
                                "output": {"format": {"type": "audio/pcm", "rate": rate}, "voice": "marina"},
                            },
                            "instructions": "Отвечай одним коротким предложением, как просили.",
                        },
                    }
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": PROMPT_TEXT}],
                        },
                    }
                )
            )
            await ws.send(json.dumps({"type": "response.create"}))

            async with asyncio.timeout(TIMEOUT):
                async for raw in ws:
                    evt = json.loads(raw)
                    et = evt.get("type", "")
                    if et == "response.output_audio.delta":
                        audio_chunks.append(base64.b64decode(evt.get("delta", "")))
                        now = time.monotonic()
                        if first_delta_at is None:
                            first_delta_at = now
                        last_delta_at = now
                    elif et == "response.done":
                        break
                    elif et == "error":
                        error_msg = evt.get("error", {}).get("message", "unknown error")
                        break
    except TimeoutError:
        error_msg = f"timeout after {TIMEOUT}s"
    except Exception as e:
        error_msg = f"{type(e).__name__}: {e}"

    pcm_bytes = b"".join(audio_chunks)
    duration_s = len(pcm_bytes) / (rate * 2) if pcm_bytes else 0.0
    ttf_ms = (first_delta_at - connect_at) * 1000 if first_delta_at else None
    stream_ms = (last_delta_at - first_delta_at) * 1000 if first_delta_at and last_delta_at else None

    result = {
        "rate": rate,
        "error": error_msg,
        "bytes": len(pcm_bytes),
        "duration_s": round(duration_s, 2),
        "ttf_ms": round(ttf_ms, 0) if ttf_ms else None,
        "stream_ms": round(stream_ms, 0) if stream_ms else None,
        "chunks": len(audio_chunks),
    }

    if pcm_bytes and not error_msg:
        path = OUT_DIR / f"yandex_{rate}.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)  # PCM16
            wav.setframerate(rate)
            wav.writeframes(pcm_bytes)
        result["wav_path"] = str(path)
        # Crude "energy in upper half of spectrum" metric: if Yandex synthesizes at, say,
        # 22050 native and we ask for 44100, the upper half (11-22 kHz) should be ~empty.
        # If it has comparable energy to the lower half, the model can actually produce
        # that frequency content. We use byte-level RMS on decimated halves as a proxy.
        result["spectral_proxy"] = _spectral_proxy(pcm_bytes, rate)

    return result


def _spectral_proxy(pcm: bytes, rate: int) -> dict:
    # Split signal into "low" (below rate/4) and "high" (above rate/4) by simple
    # alternating-sample decimation. Crude but enough to spot empty upper bands.
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    if len(samples) < 100:
        return {"lo_rms": 0, "hi_rms": 0, "hi_lo_ratio": 0}
    low = [(samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)]
    high = [(samples[i] - samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)]
    lo_rms = (sum(s * s for s in low) / len(low)) ** 0.5
    hi_rms = (sum(s * s for s in high) / len(high)) ** 0.5
    return {
        "lo_rms": round(lo_rms),
        "hi_rms": round(hi_rms),
        "hi_lo_ratio": round(hi_rms / lo_rms, 3) if lo_rms else 0,
    }


async def main(args: argparse.Namespace) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rates = args.rates or DEFAULT_RATES
    print(f"Probing rates: {rates}")
    results: list[dict] = []
    for rate in rates:
        print(f"\n→ {rate} Hz...")
        for attempt in range(args.repeats):
            res = await probe_rate(rate)
            results.append(res)
            if res["error"]:
                print(f"  attempt {attempt + 1}: ❌ {res['error']}")
            else:
                sp = res.get("spectral_proxy", {})
                ttf = f"{res['ttf_ms']:.0f}" if res["ttf_ms"] is not None else "—"
                stream = f"{res['stream_ms']:.0f}" if res["stream_ms"] is not None else "—"
                print(
                    f"  attempt {attempt + 1}: {res['bytes']:>7d} bytes  "
                    f"{res['duration_s']:>4.2f}s  ttf={ttf:>4}ms  "
                    f"stream={stream:>4}ms  hi/lo={sp.get('hi_lo_ratio', '?')}"
                )

    print("\n" + "=" * 78 + "\n=== Summary\n" + "=" * 78)
    print(f"  {'rate':>6} {'ok/N':>5} {'avg_bytes':>10} {'avg_dur':>8} {'avg_ttf':>9} {'hi/lo':>7}  notes")
    by_rate: dict[int, list[dict]] = {}
    for r in results:
        by_rate.setdefault(r["rate"], []).append(r)
    for rate, runs in by_rate.items():
        ok = [r for r in runs if not r["error"]]
        notes = "" if ok else f"ALL FAILED: {runs[0]['error']}"
        avg_bytes = int(statistics.mean(r["bytes"] for r in ok)) if ok else 0
        avg_dur = round(statistics.mean(r["duration_s"] for r in ok), 2) if ok else 0
        avg_ttf = int(statistics.mean(r["ttf_ms"] for r in ok if r["ttf_ms"])) if ok else 0
        avg_ratio = (
            round(statistics.mean(r["spectral_proxy"]["hi_lo_ratio"] for r in ok if r.get("spectral_proxy")), 3)
            if ok
            else 0
        )
        print(
            f"  {rate:>6d}   {len(ok)}/{len(runs)} {avg_bytes:>10d} {avg_dur:>7.2f}s {avg_ttf:>6d}ms  {avg_ratio:>7.3f}  {notes}"
        )

    print(f"\nWAV files in {OUT_DIR} — listen for clarity differences.")
    print("hi/lo ratio: energy in upper half of spectrum vs lower half. Near-zero on upper bands = the model")
    print("can't synthesize those frequencies (rate is over-provisioned).")
    return 0 if all(not r["error"] for r in results) else 2


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="A/B Yandex realtime audio output across sample rates: bytes, latency, spectral energy."
    )
    p.add_argument("--rates", type=int, nargs="*", help=f"Rates to probe (default {DEFAULT_RATES}).")
    p.add_argument("--repeats", type=int, default=1, help="Runs per rate (default 1).")
    return p.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
