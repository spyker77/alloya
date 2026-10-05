import argparse
import asyncio
import hashlib
import math
import statistics
import time
from pathlib import Path

import numpy as np

from src.config import CONFIG
from src.handlers.call_helpers.audio_denoise import build_noise_suppressor
from src.handlers.call_helpers.caller_vad import CallerVad
from src.handlers.call_helpers.pcm_audio import PcmResampler, lin2ulaw, ulaw2lin
from src.handlers.call_helpers.speech_gate import SpeechGate, SpeechGateModel, admitted_onset, speech_gate_model

FRAME_MS = 20
ULAW_8K_FRAME = int(8000 * FRAME_MS / 1000)
PCM24_FRAME = int(24000 * 2 * FRAME_MS / 1000)


def _sample_ulaw_frame() -> bytes:
    rng = np.random.default_rng(1)
    pcm = (rng.normal(0, 3000, ULAW_8K_FRAME).clip(-32768, 32767)).astype("<i2").tobytes()
    return lin2ulaw(pcm)


def _sample_pcm24_frame() -> bytes:
    rng = np.random.default_rng(2)
    return (rng.normal(0, 3000, PCM24_FRAME // 2).clip(-32768, 32767)).astype("<i2").tobytes()


def _inbound(frame: bytes, suppressor, gate: SpeechGate, vad: CallerVad, resampler: PcmResampler) -> bytes:
    near = ulaw2lin(frame)
    pcm8k, voice = suppressor.process_with_voice(near)
    gate.observe(near)
    for voiced in voice:
        vad.observe(admitted_onset(voiced, gate.open, vad.speaking), 10)
    return resampler.push(pcm8k)


def _outbound(pcm24: bytes, resampler: PcmResampler) -> bytes:
    return lin2ulaw(resampler.push(pcm24))


def _pct(xs: list[float], p: float) -> float:
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))]


def _microbench(iters: int, model: SpeechGateModel) -> None:
    suppressor = build_noise_suppressor()
    gate, vad = SpeechGate(8000, model), CallerVad()
    up, down = PcmResampler(8000, 24000), PcmResampler(24000, 8000)
    ulaw, pcm24 = _sample_ulaw_frame(), _sample_pcm24_frame()
    pcm8k = ulaw2lin(ulaw)
    stages = {
        "ulaw2lin (decode)": lambda: ulaw2lin(ulaw),
        "noise suppress": lambda: suppressor.process(pcm8k),
        "speech gate": lambda: gate.observe(pcm8k),
        "resample 8k→24k": lambda: up.push(pcm8k),
        "resample 24k→8k": lambda: down.push(pcm24),
        "lin2ulaw (encode)": lambda: lin2ulaw(pcm8k),
        "FULL inbound": lambda: _inbound(ulaw, suppressor, gate, vad, up),
        "FULL outbound": lambda: _outbound(pcm24, down),
    }
    print(f"\nper-frame cost — single thread, {iters} iters, 20 ms frame\n" + "─" * 58)
    print(f"  {'stage':22} {'p50':>8} {'p95':>8} {'p99':>8}   (µs)")
    for name, fn in stages.items():
        fn()
        times = []
        for _ in range(iters):
            t0 = time.perf_counter()
            fn()
            times.append((time.perf_counter() - t0) * 1e6)
        print(f"  {name:22} {statistics.median(times):>8.1f} {_pct(times, 0.95):>8.1f} {_pct(times, 0.99):>8.1f}")


async def _one_call(
    ulaw: bytes,
    pcm24: bytes,
    frames: int,
    model: SpeechGateModel,
    latencies: list[float],
    lateness: list[float],
) -> None:
    suppressor = build_noise_suppressor()
    gate, vad = SpeechGate(8000, model), CallerVad()
    up, down = PcmResampler(8000, 24000), PcmResampler(24000, 8000)
    start = time.perf_counter()
    for index in range(frames):
        due = start + index * FRAME_MS / 1000
        await asyncio.sleep(max(0, due - time.perf_counter()))
        t0 = time.perf_counter()
        lateness.append(max(0, t0 - due) * 1000)
        _inbound(ulaw, suppressor, gate, vad, up)
        _outbound(pcm24, down)
        latencies.append((time.perf_counter() - t0) * 1000)


async def _loop_lag(frames: int, lags: list[float]) -> None:
    start = time.perf_counter()
    for index in range(frames):
        due = start + (index + 1) * FRAME_MS / 1000
        await asyncio.sleep(max(0, due - time.perf_counter()))
        lags.append(max(0, time.perf_counter() - due) * 1000)


async def _concurrency_sweep(levels: list[int], seconds: float, model: SpeechGateModel) -> None:
    ulaw, pcm24 = _sample_ulaw_frame(), _sample_pcm24_frame()
    frames = math.ceil(seconds * 1000 / FRAME_MS)
    print(f"\ncarrier DSP components — {frames} offered frames/call, {FRAME_MS} ms cadence\n" + "─" * 100)
    print("Synthetic noise; per-call state; synchronous loop processing. No EOU, vendor APIs, DB or transport load.")
    print("Absolute deadlines; late frames are processed, not dropped. This is not a capacity verdict.")
    print(
        f"  {'calls':>6} {'frame p50':>10} {'frame p99':>10} {'dispatch p99':>13} "
        f"{'loop-lag p99':>13} {'late >20ms':>10} {'done/offered':>14} {'elapsed':>9}"
    )
    for n in levels:
        latencies: list[float] = []
        lags: list[float] = []
        lateness: list[float] = []
        calls = [_one_call(ulaw, pcm24, frames, model, latencies, lateness) for _ in range(n)]
        started = time.perf_counter()
        await asyncio.gather(_loop_lag(frames, lags), *calls)
        elapsed = time.perf_counter() - started
        p50, p99 = statistics.median(latencies), _pct(latencies, 0.99)
        lag99 = _pct(lags, 0.99) if lags else 0.0
        late = sum(value > FRAME_MS for value in lateness)
        processed = f"{len(latencies)}/{n * frames}"
        print(
            f"  {n:>6} {p50:>9.2f}m {p99:>9.2f}m {_pct(lateness, 0.99):>12.2f}m "
            f"{lag99:>12.2f}m {late:>10} {processed:>14} {elapsed:>8.2f}s"
        )


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iters", type=int, default=5000, help="microbench iterations")
    ap.add_argument("--seconds", type=float, default=4.0, help="seconds per concurrency level")
    ap.add_argument("--levels", type=int, nargs="+", default=[1, 5, 10, 25, 50, 100, 200])
    args = ap.parse_args()
    if (
        args.iters < 1
        or not math.isfinite(args.seconds)
        or args.seconds <= 0
        or any(level < 1 for level in args.levels)
    ):
        ap.error("Iterations, duration and concurrency levels must be positive")

    path = Path(CONFIG.SPEECH_GATE_MODEL_PATH)
    if not path.is_file():
        ap.error(f"Configured speech gate model is missing: {path}")
    model = speech_gate_model()
    if model is None:
        ap.error("Configured speech gate model could not be loaded")
    print(f"Speech gate: {path}; sha256={hashlib.sha256(path.read_bytes()).hexdigest()}")
    _microbench(args.iters, model)
    await _concurrency_sweep(args.levels, args.seconds, model)


if __name__ == "__main__":
    asyncio.run(main())
