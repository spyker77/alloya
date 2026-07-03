import argparse
import asyncio
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from src.handlers.call_helpers.audio_denoise import build_noise_suppressor
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin

FRAME_MS = 20
ULAW_8K_FRAME = int(8000 * FRAME_MS / 1000)  # 160 bytes = 20 ms of µ-law @ 8 kHz
PCM24_FRAME = int(24000 * 2 * FRAME_MS / 1000)  # 960 bytes = 20 ms of PCM16 @ 24 kHz
BUDGET_MS = FRAME_MS  # a frame's threaded work must finish before the next frame lands


def _sample_ulaw_frame() -> bytes:
    rng = np.random.default_rng(1)
    pcm = (rng.normal(0, 3000, ULAW_8K_FRAME).clip(-32768, 32767)).astype("<i2").tobytes()
    return lin2ulaw(pcm)


def _sample_pcm24_frame() -> bytes:
    rng = np.random.default_rng(2)
    return (rng.normal(0, 3000, PCM24_FRAME // 2).clip(-32768, 32767)).astype("<i2").tobytes()


def _inbound(frame: bytes, suppressor) -> bytes:
    # Carrier → Yandex: decode µ-law, suppress noise (8 kHz leg), upsample to 24 kHz.
    pcm8k = suppressor.process(ulaw2lin(frame))
    return resample_pcm16(pcm8k, 8000, 24000)


def _outbound(pcm24: bytes) -> bytes:
    # Yandex → carrier: downsample to 8 kHz, encode µ-law.
    return lin2ulaw(resample_pcm16(pcm24, 24000, 8000))


def _pct(xs: list[float], p: float) -> float:
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))]


def _microbench(iters: int) -> None:
    suppressor = build_noise_suppressor()
    ulaw, pcm24 = _sample_ulaw_frame(), _sample_pcm24_frame()
    pcm8k = ulaw2lin(ulaw)
    stages = {
        "ulaw2lin (decode)": lambda: ulaw2lin(ulaw),
        "noise suppress": lambda: suppressor.process(pcm8k),
        "resample 8k→24k": lambda: resample_pcm16(pcm8k, 8000, 24000),
        "resample 24k→8k": lambda: resample_pcm16(pcm24, 24000, 8000),
        "lin2ulaw (encode)": lambda: lin2ulaw(pcm8k),
        "FULL inbound": lambda: _inbound(ulaw, suppressor),
        "FULL outbound": lambda: _outbound(pcm24),
    }
    print(f"\nper-frame cost — single thread, {iters} iters, 20 ms frame\n" + "─" * 58)
    print(f"  {'stage':22} {'p50':>8} {'p95':>8} {'p99':>8}   (µs)")
    for name, fn in stages.items():
        fn()  # warm
        times = []
        for _ in range(iters):
            t0 = time.perf_counter()
            fn()
            times.append((time.perf_counter() - t0) * 1e6)
        print(f"  {name:22} {statistics.median(times):>8.1f} {_pct(times, 0.95):>8.1f} {_pct(times, 0.99):>8.1f}")


async def _one_call(suppressor, ulaw: bytes, pcm24: bytes, seconds: float, latencies: list[float]) -> None:
    # One call: each 20 ms window offloads an inbound + outbound frame to the pool, like the live handler.
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        t0 = time.perf_counter()
        await asyncio.to_thread(_inbound, ulaw, suppressor)
        await asyncio.to_thread(_outbound, pcm24)
        latencies.append((time.perf_counter() - t0) * 1000)  # ms to complete this frame's threaded work
        slack = FRAME_MS / 1000 - (time.perf_counter() - t0)
        if slack > 0:
            await asyncio.sleep(slack)  # hold the real 20 ms cadence


async def _loop_lag(seconds: float, lags: list[float]) -> None:
    # Event-loop responsiveness: how late does a 20 ms sleep actually wake? (starvation detector)
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        t0 = time.perf_counter()
        await asyncio.sleep(FRAME_MS / 1000)
        lags.append((time.perf_counter() - t0) * 1000 - FRAME_MS)


async def _concurrency_sweep(levels: list[int], workers: int, seconds: float) -> None:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=workers))
    suppressor = build_noise_suppressor()
    ulaw, pcm24 = _sample_ulaw_frame(), _sample_pcm24_frame()
    print(
        f"\nconcurrency sweep — {workers} pool workers, {seconds:.0f}s/level, budget {BUDGET_MS} ms/frame\n" + "─" * 58
    )
    print(f"  {'calls':>6} {'frame p50':>10} {'frame p99':>10} {'loop-lag p99':>13}   verdict")
    for n in levels:
        latencies: list[float] = []
        lags: list[float] = []
        calls = [_one_call(suppressor, ulaw, pcm24, seconds, latencies) for _ in range(n)]
        await asyncio.gather(_loop_lag(seconds, lags), *calls)
        p50, p99 = statistics.median(latencies), _pct(latencies, 0.99)
        lag99 = _pct(lags, 0.99) if lags else 0.0
        verdict = "ok" if p99 < BUDGET_MS * 0.5 else ("⚠ tight" if p99 < BUDGET_MS else "❌ over budget")
        print(f"  {n:>6} {p50:>9.2f}m {p99:>9.2f}m {lag99:>12.2f}m   {verdict}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iters", type=int, default=5000, help="microbench iterations")
    ap.add_argument("--workers", type=int, default=2, help="thread-pool workers (model a prod pod's vCPU)")
    ap.add_argument("--seconds", type=float, default=4.0, help="seconds per concurrency level")
    ap.add_argument("--levels", type=int, nargs="+", default=[1, 5, 10, 25, 50, 100, 200])
    args = ap.parse_args()

    _microbench(args.iters)
    await _concurrency_sweep(args.levels, args.workers, args.seconds)


if __name__ == "__main__":
    asyncio.run(main())
