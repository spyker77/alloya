import argparse
import os
import statistics
import threading
import time

from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.audio import FRAME_SECONDS, CallRecorder
from src.handlers.call_helpers.constants import AUDIO

LEVELS = [1, 5, 10, 25, 50, 100]
FRAME = b"\x10\x00" * (AUDIO.FRAME_BYTES // 2)
DRIFT_BUDGET = 0.10  # a tape 10% off the wall time it lived is no longer a faithful record


def feed(recorder: CallRecorder, seconds: float, stop: threading.Event) -> None:
    deadline = time.monotonic() + seconds
    next_frame = time.monotonic()
    while not stop.is_set() and time.monotonic() < deadline:
        recorder.enqueue(AudioSourceEnum.CALLER, FRAME)
        recorder.enqueue(AudioSourceEnum.ASSISTANT, FRAME)
        next_frame += FRAME_SECONDS
        sleep_for = next_frame - time.monotonic()
        if sleep_for > 0:
            time.sleep(sleep_for)


def run_level(calls: int, seconds: float) -> dict:
    recorders = [CallRecorder() for _ in range(calls)]
    stop = threading.Event()
    threads_before = threading.active_count()

    cpu_before = time.process_time()
    outer = time.monotonic()
    live_from: dict[int, float] = {}
    for i, r in enumerate(recorders):
        r.start()
        live_from[i] = time.monotonic()
    feeders = [threading.Thread(target=feed, args=(r, seconds, stop), daemon=True) for r in recorders]
    for f in feeders:
        f.start()
    for f in feeders:
        f.join()
    threads_peak = threading.active_count()

    drifts = []
    for i, r in enumerate(recorders):
        lived = time.monotonic() - live_from[i]
        _, _, duration = r.stop_and_get_mp3()
        if lived > 0:
            drifts.append(abs(duration - lived) / lived)
    wall = time.monotonic() - outer
    cpu = time.process_time() - cpu_before
    stop.set()
    return {
        "calls": calls,
        "wall_s": round(wall, 2),
        "cpu_s": round(cpu, 2),
        "cpu_per_call": round(cpu / calls, 3),
        "threads": threads_peak - threads_before,
        "drift_max": round(max(drifts), 4) if drifts else 0.0,
        "drift_median": round(statistics.median(drifts), 4) if drifts else 0.0,
        "ok": bool(drifts) and max(drifts) <= DRIFT_BUDGET,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=8.0)
    parser.add_argument("--levels", type=int, nargs="*", default=LEVELS)
    args = parser.parse_args()

    print(f"cores={os.cpu_count()} poll_interval={AUDIO.RECORDER_POLL_INTERVAL}s frame={FRAME_SECONDS}s")
    print(
        f"{'calls':>6} {'wall':>7} {'cpu':>7} {'cpu/call':>9} {'threads':>8} {'drift_med':>10} {'drift_max':>10}  verdict"
    )

    ceiling = None
    for calls in args.levels:
        r = run_level(calls, args.seconds)
        verdict = "ok" if r["ok"] else f"DRIFT >{DRIFT_BUDGET:.0%}"
        print(
            f"{r['calls']:>6} {r['wall_s']:>7} {r['cpu_s']:>7} {r['cpu_per_call']:>9} "
            f"{r['threads']:>8} {r['drift_median']:>10} {r['drift_max']:>10}  {verdict}"
        )
        if not r["ok"] and ceiling is None:
            ceiling = calls

    print()
    print(f"first level to break the {DRIFT_BUDGET:.0%} drift budget: {ceiling if ceiling else 'none tested'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
