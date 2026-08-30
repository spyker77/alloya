import argparse
import asyncio
from pathlib import Path

import numpy as np

from src.ai.eou.detector import EndOfUtteranceDetector

from . import ru_corpus
from .audio import add_noise, decode_to_16k, degrade_via_8k

SILENCE_LEADS_MS = [0, 20, 40, 60, 100, 200, 400]
FALSE_CUTOFF_BUDGETS = [0.01, 0.02, 0.05]
CONDITIONS = {
    "clean-16k": lambda a: a,
    "via-8k": degrade_via_8k,
    "8k+noise10dB": lambda a: add_noise(degrade_via_8k(a), 10),
}


def load_clips(shards, lang, synthetic, cap):
    import pyarrow.parquet as pq  # noqa: PLC0415 — pyarrow is not a backend dep; only this optional path needs it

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
                    (
                        decode_to_16k(t.column("audio")[i].as_py()["bytes"]),
                        t.column("endpoint_bool")[i].as_py(),
                    )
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


def threshold_for(y, p, budget):
    for thr in np.linspace(0.01, 0.99, 197):
        pred = p > thr
        if (pred & ~y).sum() / max(1, (~y).sum()) <= budget:
            return float(thr)
    return None


def rates_at(y, p, thr):
    pred = p > thr
    fpr = (pred & ~y).sum() / max(1, (~y).sum())
    fnr = (~pred & y).sum() / max(1, y.sum())
    return fpr, fnr


def holdout_report(y, p, sources, fit_fraction):
    unique = sorted(set(sources))
    cut = max(1, int(len(unique) * fit_fraction))
    fit_ids = set(unique[:cut])
    fit = np.array([s in fit_ids for s in sources])
    print(
        f"\n[held out by recording]  fit on {fit.sum()} clips / {len(fit_ids)} recordings, "
        f"scored on {(~fit).sum()} clips / {len(unique) - len(fit_ids)} unseen recordings"
    )
    print(f"    {'budget':>7} {'threshold':>10} {'fit FPR':>8} {'HELD-OUT FPR':>13} {'HELD-OUT FNR':>13}")
    for budget in FALSE_CUTOFF_BUDGETS:
        thr = threshold_for(y[fit], p[fit], budget)
        if thr is None:
            print(f"    {budget:>6.0%} {'unreachable':>10}")
            continue
        fit_fpr, _ = rates_at(y[fit], p[fit], thr)
        out_fpr, out_fnr = rates_at(y[~fit], p[~fit], thr)
        print(f"    {budget:>6.0%} {thr:>10.2f} {fit_fpr:>7.1%} {out_fpr:>12.1%} {out_fnr:>12.1%}")


def with_trailing_silence(audio, lead_ms):
    return np.concatenate([audio, np.zeros(int(16000 * lead_ms / 1000), dtype=np.float32)])


def silence_sweep(det, clips, y, degrade):
    print("\n[how early can it decide?]  trailing silence before the decision, via-8k")
    print(f"    {'lead':>6} {'AUC':>7} {'meanP done':>11} {'meanP mid':>10} {'FPR@0.90':>9} {'FNR@0.90':>9}")
    for lead in SILENCE_LEADS_MS:
        p = np.array([det.decide(degrade(with_trailing_silence(w, lead)), 0.5).probability for w, _ in clips])
        pred = p > 0.90
        fpr = (pred & ~y).sum() / max(1, (~y).sum())
        fnr = (~pred & y).sum() / max(1, y.sum())
        print(f"    {lead:>4}ms {auc(y, p):>7.3f} {p[y].mean():>11.2f} {p[~y].mean():>10.2f} {fpr:>8.1%} {fnr:>8.1%}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data-dir", help="pipecat eval shards (English/RU rows with native labels)")
    ap.add_argument("--ru-cache-dir", type=Path, help="self-labelling Russian corpus (see ru_corpus.py)")
    ap.add_argument("--ru-audio-dir", type=Path, default=None, help="label real caller-only recordings, not TTS")
    ap.add_argument("--lang", default="eng")
    ap.add_argument(
        "--synthetic",
        action="store_true",
        help="use TTS rows (required for rus — no real-human RU exists)",
    )
    ap.add_argument("--cap", type=int, default=1200)
    ap.add_argument("--silence-sweep", action="store_true", help="how early can the detector decide?")
    ap.add_argument(
        "--holdout",
        type=float,
        default=0.0,
        help="fraction of RECORDINGS used to fit the threshold; the rest scores it unseen",
    )
    ap.add_argument("--lead-ms", type=int, default=0, help="trailing silence granted before the decision")
    args = ap.parse_args()

    det = EndOfUtteranceDetector(args.model)
    if args.ru_cache_dir:
        clips = asyncio.run(ru_corpus.build_or_load(args.ru_cache_dir, args.ru_audio_dir))
        source = f"ru-self-labelled ({'recorded' if args.ru_audio_dir else 'tts'})"
    elif args.data_dir:
        clips = load_clips(sorted(Path(args.data_dir).glob("*.parquet")), args.lang, args.synthetic, args.cap)
        source = f"lang={args.lang} synthetic={args.synthetic}"
    else:
        raise SystemExit("Pass --data-dir (pipecat eval set) or --ru-cache-dir (self-labelling RU corpus)")
    y = np.array([c for _, c in clips])
    print(f"{source}  n={len(clips)}  complete={y.mean():.0%}\n")
    sources = ru_corpus.recordings(args.ru_cache_dir) if args.holdout and args.ru_cache_dir else None
    if args.holdout and sources is None:
        raise SystemExit("--holdout needs --ru-cache-dir (recording ids come from its manifest)")

    if args.silence_sweep:
        silence_sweep(det, clips, y, CONDITIONS["via-8k"])
        return

    if args.lead_ms:
        clips = [(with_trailing_silence(w, args.lead_ms), complete) for w, complete in clips]
        print(f"decision granted {args.lead_ms}ms of trailing silence\n")

    for cond, fn in CONDITIONS.items():
        p = np.array([det.decide(fn(w), 0.5).probability for w, _ in clips])
        print(f"[{cond}]  AUC={auc(y, p):.3f}  meanP complete={p[y].mean():.2f} incomplete={p[~y].mean():.2f}")
        sweep(y, p)
        print("    recommended operating points:")
        recommend(y, p)
        if sources:
            holdout_report(y, p, sources, args.holdout)
        print()


if __name__ == "__main__":
    main()
