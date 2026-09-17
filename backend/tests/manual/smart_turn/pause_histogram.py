import argparse
from pathlib import Path

import numpy as np

from ._audio import decode_to_16k, degrade_via_8k

SAMPLE_RATE = 16000
FRAME_MS = 10
WINDOWS_MS = [200, 300, 400, 500, 700, 900, 1100, 1300, 1500]  # 200-400 probe the fast end, 1100+ the slow end


def _frame_rms(audio: np.ndarray) -> np.ndarray:
    n = int(SAMPLE_RATE * FRAME_MS / 1000)
    usable = len(audio) - (len(audio) % n)
    if usable <= 0:
        return np.zeros(0, dtype=np.float32)
    return np.sqrt(np.mean(audio[:usable].reshape(-1, n).astype(np.float32) ** 2, axis=1))


def internal_pauses_ms(audio: np.ndarray, floor_ratio: float) -> list[int]:
    rms = _frame_rms(audio)
    if rms.size == 0:
        return []
    speech = rms > (float(np.percentile(rms, 95)) * floor_ratio)
    idx = np.flatnonzero(speech)
    if idx.size < 2:
        return []
    pauses = []
    run = 0
    for i in range(idx[0], idx[-1] + 1):  # bounded by first/last speech → trailing silence excluded by construction
        if speech[i]:
            if run:
                pauses.append(run * FRAME_MS)
            run = 0
        else:
            run += 1
    return pauses


def load_real_human(shards: list[Path], lang: str, cap: int) -> list[np.ndarray]:
    import pyarrow.parquet as pq  # noqa: PLC0415 — pyarrow is not a backend dep; only this optional path needs it

    clips: list[np.ndarray] = []
    for f in shards:
        try:
            t = pq.read_table(f, columns=["audio", "language", "synthetic"])
        except Exception:
            continue
        langs, syn, audio = t.column("language").to_pylist(), t.column("synthetic").to_pylist(), t.column("audio")
        for i in range(len(langs)):
            if langs[i] != lang or syn[i]:  # synthetic=True → TTS pauses are generated, not thought
                continue
            raw = audio[i].as_py()
            blob = raw.get("bytes") if isinstance(raw, dict) else raw
            try:
                clips.append(decode_to_16k(blob))
            except Exception:
                continue
            if len(clips) >= cap:
                return clips
    return clips


def main() -> None:
    p = argparse.ArgumentParser(description="False-cutoff rate vs VAD window, measured on real human pauses.")
    p.add_argument("--data-dir", required=True, help="dir of smart-turn-data parquet shards")
    p.add_argument("--lang", default="eng", help="real-human rows only exist for eng in this eval set")
    p.add_argument("--cap", type=int, default=400, help="clips to analyse")
    p.add_argument("--via-8k", action="store_true", help="band-limit through a real 8k phone path first")
    p.add_argument("--floor", type=float, default=0.08, help="speech threshold as a ratio of the clip's p95 RMS")
    p.add_argument("--windows", nargs="+", type=int, default=WINDOWS_MS, help="candidate windows in ms")
    a = p.parse_args()

    shards = sorted(Path(a.data_dir).glob("*.parquet"))
    clips = load_real_human(shards, a.lang, a.cap)
    if not clips:
        raise SystemExit(f"no real-human '{a.lang}' clips found in {a.data_dir}")
    if a.via_8k:
        clips = [degrade_via_8k(c) for c in clips]

    pauses = [ms for c in clips for ms in internal_pauses_ms(c, a.floor)]
    if not pauses:
        raise SystemExit("no internal pauses detected — check --floor")
    arr = np.array(pauses)
    secs = sum(len(c) for c in clips) / SAMPLE_RATE

    print(f"clips={len(clips)} ({secs / 60:.1f} min of real {a.lang} speech){'  via-8k' if a.via_8k else ''}")
    print(f"internal pauses={len(arr)}  ({len(arr) / (secs / 60):.0f} per minute of speech)")
    print(f"median={np.median(arr):.0f}ms  p90={np.percentile(arr, 90):.0f}ms  p99={np.percentile(arr, 99):.0f}ms\n")
    print(f"  {'window':>8}{'false-cutoff rate':>20}{'per min of speech':>20}")
    for w in a.windows:
        hit = int((arr >= w).sum())
        print(f"  {w:>6}ms{hit / len(arr):>19.1%}{hit / (secs / 60):>19.2f}")
    print("\nRead: the rate is the share of a caller's thinking-pauses that this window would cut off mid-thought.")
    print("Censored at the clip edge and measured on English — treat as a FLOOR and a ranking, not RU truth.")


if __name__ == "__main__":
    main()
