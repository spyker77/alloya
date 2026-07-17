import argparse
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from .audio import add_noise, decode_to_16k, degrade_via_8k
from .detector import SmartTurnDetector

CONDITIONS = {
    "clean-16k": lambda a: a,
    "via-8k": degrade_via_8k,
    "8k+noise10dB": lambda a: add_noise(degrade_via_8k(a), 10),
}
FALSE_CUTOFF_BUDGETS = [0.01, 0.02, 0.05]


def load_clips(shards, lang, synthetic, cap):
    clips = []
    for f in shards:
        try:
            t = pq.read_table(f, columns=["audio", "language", "endpoint_bool", "synthetic"])
        except Exception:
            continue
        lg, sy = t.column("language").to_pylist(), t.column("synthetic").to_pylist()
        for i in range(len(lg)):
            if lg[i] == lang and sy[i] == synthetic:
                clips.append(
                    (decode_to_16k(t.column("audio")[i].as_py()["bytes"]), t.column("endpoint_bool")[i].as_py())
                )
                if len(clips) >= cap:
                    return clips
    return clips


def auc(y, p):
    pos, neg = p[y], p[~y]
    return float((pos[:, None] > neg[None, :]).mean()) if len(pos) and len(neg) else float("nan")


def sweep(y, p):
    print(f"    {'thr':>5} {'false-cutoff(FPR)':>17} {'missed-endpoint(FNR)':>21} {'acc':>7}")
    for thr in (0.3, 0.5, 0.7, 0.8, 0.9):
        pred = p > thr
        fpr = (pred & ~y).sum() / max(1, (~y).sum())
        fnr = (~pred & y).sum() / max(1, y.sum())
        acc = (pred == y).mean()
        print(f"    {thr:>5.2f} {fpr:>16.1%} {fnr:>20.1%} {acc:>6.1%}")


def recommend(y, p):
    grid = np.linspace(0.01, 0.99, 197)
    for budget in FALSE_CUTOFF_BUDGETS:
        best = None
        for thr in grid:
            pred = p > thr
            fpr = (pred & ~y).sum() / max(1, (~y).sum())
            if fpr <= budget:
                fnr = (~pred & y).sum() / max(1, y.sum())
                best = (thr, fpr, fnr)
                break
        if best:
            print(
                f"    false-cutoff <= {budget:.0%}: threshold={best[0]:.2f}  (actual FPR={best[1]:.1%}, missed-endpoint={best[2]:.1%})"
            )
        else:
            print(f"    false-cutoff <= {budget:.0%}: NOT achievable on this set")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--lang", default="eng")
    ap.add_argument(
        "--synthetic", action="store_true", help="use TTS rows (required for rus — no real-human RU exists)"
    )
    ap.add_argument("--cap", type=int, default=1200)
    args = ap.parse_args()

    det = SmartTurnDetector(args.model)
    shards = sorted(Path(args.data_dir).glob("*.parquet"))
    clips = load_clips(shards, args.lang, args.synthetic, args.cap)
    y = np.array([c for _, c in clips])
    print(f"lang={args.lang} synthetic={args.synthetic}  n={len(clips)}  complete={y.mean():.0%}\n")

    for cond, fn in CONDITIONS.items():
        p = np.array([det.p_complete(fn(w)) for w, _ in clips])
        print(f"[{cond}]  AUC={auc(y, p):.3f}  meanP complete={p[y].mean():.2f} incomplete={p[~y].mean():.2f}")
        sweep(y, p)
        print("    recommended operating points:")
        recommend(y, p)
        print()


if __name__ == "__main__":
    main()
