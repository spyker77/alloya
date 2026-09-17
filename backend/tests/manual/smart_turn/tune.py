import argparse
import asyncio
from pathlib import Path

import numpy as np

from src.ai.eou.detector import EndOfUtteranceDetector
from src.config import Config
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_EXTENSION_MS,
    CALL_VAD_SILENCE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
)

from . import _corpus as corpus
from ._audio import add_noise, decode_to_16k, degrade_via_8k, through_carrier_leg

SILENCE_LEADS_MS = [0, 20, 40, 60, 100, 200, 400]
FALSE_CUTOFF_BUDGETS = [0.01, 0.02, 0.05]
POLICY_RUNG_LEADS_MS = tuple(
    MANUAL_SPECULATIVE_SILENCE_MS + rung * MANUAL_MISSED_ENDPOINT_RESCORE_MS for rung in range(3)
)
POLICY_INFERENCE_MS = 86
POLICY_COMMIT_MS = tuple(max(MANUAL_ENDPOINT_SILENCE_MS, lead + POLICY_INFERENCE_MS) for lead in POLICY_RUNG_LEADS_MS)
POLICY_CAP_MS = CALL_VAD_SILENCE_MS
POLICY_GRID = np.round(np.linspace(0.50, 0.99, 50), 2)
POLICY_CHUNK = 5000
CONDITIONS = {
    "clean-16k": lambda a: a,
    "via-8k": degrade_via_8k,
    "8k+noise10dB": lambda a: add_noise(degrade_via_8k(a), 10),
    "via-leg-none": lambda a: through_carrier_leg(a, False, False),
    "via-leg-aec": lambda a: through_carrier_leg(a, True, False),
    "via-leg-ns": lambda a: through_carrier_leg(a, False, True),
    "via-leg": lambda a: through_carrier_leg(a, True, True),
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


def _false_cutoff_rate(labels, hits, partial_survival):
    partial_hits = hits[~labels]
    if not len(partial_hits):
        return float("nan")
    survival = np.asarray(partial_survival)
    first_hit = np.full(len(partial_hits), -1, dtype=int)
    for rung in range(partial_hits.shape[1]):
        first_hit[(first_hit < 0) & partial_hits[:, rung]] = rung
    cost = np.where(first_hit < 0, 0.0, survival[np.maximum(first_hit, 0)])
    return float(cost.mean())


def policy_rates(y, probabilities, policy, mask, partial_survival):
    selected = np.ones(len(y), dtype=bool) if mask is None else mask
    labels = y[selected]
    scores = probabilities[selected, : len(policy)]
    hits = scores > np.asarray(policy)
    false_cutoff = _false_cutoff_rate(labels, hits, partial_survival)
    model_closed, _, delays = _endpoint_outcomes(labels, hits, scores[:, -1] < policy[-1])
    return float(false_cutoff), float((~model_closed).mean()), float(delays.mean())


def _endpoint_outcomes(labels, hits, extended):
    endpoint_hits = hits[labels]
    model_closed = endpoint_hits.any(axis=1)
    first = endpoint_hits.argmax(axis=1)
    commit_ms = np.asarray(POLICY_COMMIT_MS[: hits.shape[1]])
    cap_ms = POLICY_CAP_MS + extended[labels] * CALL_VAD_SILENCE_EXTENSION_MS
    delays = np.where(model_closed, commit_ms[first], cap_ms)
    return model_closed, first, delays


def policy_latency_shape(y, probabilities, policy, mask):
    selected = np.ones(len(y), dtype=bool) if mask is None else mask
    labels = y[selected]
    scores = probabilities[selected, : len(policy)]
    hits = scores > np.asarray(policy)
    model_closed, first, delays = _endpoint_outcomes(labels, hits, scores[:, -1] < policy[-1])
    rung_rates = tuple(float((model_closed & (first == rung)).mean()) for rung in range(len(policy)))
    return (
        float(np.percentile(delays, 50, method="higher")),
        float(np.percentile(delays, 90, method="higher")),
        rung_rates,
    )


def all_policies():
    grid = np.meshgrid(POLICY_GRID, POLICY_GRID, POLICY_GRID, indexing="ij")
    return np.stack(grid, axis=-1).reshape(-1, len(POLICY_RUNG_LEADS_MS))


def best_policies(y, probabilities, fit, partial_survival):
    policies = all_policies()
    labels = y[fit]
    scores = probabilities[fit]
    best = dict.fromkeys(FALSE_CUTOFF_BUDGETS)
    commit_ms = np.asarray(POLICY_COMMIT_MS)
    for start in range(0, len(policies), POLICY_CHUNK):
        chunk = policies[start : start + POLICY_CHUNK]
        hits = scores[None, :, :] > chunk[:, None, :]
        partial = hits[:, ~labels, :]
        survival = np.asarray(partial_survival)
        false_cost = (
            partial[:, :, 0]
            + (~partial[:, :, 0] & partial[:, :, 1]) * survival[1]
            + (~partial[:, :, 0] & ~partial[:, :, 1] & partial[:, :, 2]) * survival[2]
        )
        false_cutoff = false_cost.mean(axis=1)
        endpoint_hits = hits[:, labels, :]
        model_closed = endpoint_hits.any(axis=2)
        first = endpoint_hits.argmax(axis=2)
        cap_ms = POLICY_CAP_MS + (scores[None, labels, -1] < chunk[:, None, -1]) * CALL_VAD_SILENCE_EXTENSION_MS
        delays = np.where(model_closed, commit_ms[first], cap_ms).mean(axis=1)
        for budget in FALSE_CUTOFF_BUDGETS:
            eligible = np.flatnonzero(false_cutoff <= budget)
            if not len(eligible):
                continue
            index = min(eligible, key=lambda i: (delays[i], false_cutoff[i], -chunk[i].sum()))
            candidate = (
                float(delays[index]),
                float(false_cutoff[index]),
                tuple(float(value) for value in chunk[index]),
            )
            incumbent = best[budget]
            objective = (candidate[0], candidate[1], -sum(candidate[2]))
            incumbent_objective = (incumbent[0], incumbent[1], -sum(incumbent[2])) if incumbent is not None else None
            if incumbent_objective is None or objective < incumbent_objective:
                best[budget] = candidate
    return best


def parse_schedule(spec: str) -> tuple[float, ...]:
    schedule = tuple(float(part) for part in spec.split(",") if part)
    if not 1 <= len(schedule) <= 3 or any(not 0 < value < 1 for value in schedule):
        raise ValueError(f"a schedule is one to three probabilities in (0, 1): {spec!r}")
    return schedule


def policy_report(det, clips, y, degrade, sources, fit_fraction, partial_survival, candidates=()):
    print(
        f"    scoring candidate rungs at {POLICY_RUNG_LEADS_MS}ms; modeled commits={POLICY_COMMIT_MS}ms; "
        f"cap={POLICY_CAP_MS}ms, below-final-threshold cap={POLICY_CAP_MS + CALL_VAD_SILENCE_EXTENSION_MS}ms; "
        f"grid={len(POLICY_GRID)}^3={len(POLICY_GRID) ** 3:,} policies; "
        f"partial survival={tuple(round(v, 3) for v in partial_survival)}"
    )
    probabilities = np.column_stack(
        [
            [det.decide(degrade(with_trailing_silence(wave, lead)), 0.5).probability for wave, _ in clips]
            for lead in POLICY_RUNG_LEADS_MS
        ]
    )
    fit = np.ones(len(y), dtype=bool)
    if sources is not None and fit_fraction:
        unique = sorted(set(sources))
        cut = max(1, int(len(unique) * fit_fraction))
        fit_ids = set(unique[:cut])
        fit = np.array([source in fit_ids for source in sources])
        print(
            f"    fit={fit.sum()} clips/{len(fit_ids)} recordings; "
            f"holdout={(~fit).sum()} clips/{len(unique) - len(fit_ids)} recordings"
        )

    print(f"    {'policy':>20} {'split':>8} {'cum FPR':>9} {'cap rate':>9} {'mean':>7} {'p50':>7} {'p90':>7}  closes")
    controls = {
        "flat-0.81": (0.81, 0.81, 0.81),
        "old-default": (0.81, 0.99, 0.99),
        "one-rung-0.94": (0.94,),
        "previous-flat-97": (0.97, 0.97),
        "strict-fast-98": (0.99, 0.98),
        "strict-fast": (0.99, 0.97),
        "strict-fast-95": (0.99, 0.95),
        "strict-fast-94": (0.99, 0.94),
        "superseded-995": (0.995, 0.96),
        "superseded-99-96": (0.99, 0.96),
        "shipping": tuple(Config.model_fields["EOU_RUNG_THRESHOLDS"].default),
        "rejected-0.97": (0.97, 0.99, 0.99),
        "strict": (0.99, 0.99, 0.99),
        "patient-first": (0.99, 0.99, 0.81),
    }
    for schedule in candidates:
        controls[f"candidate-{'-'.join(str(value) for value in schedule)}"] = schedule
    for name, policy in controls.items():
        for split, mask in (("fit", fit), ("holdout", ~fit)):
            if not mask.any():
                continue
            fpr, cap_rate, mean_eou = policy_rates(y, probabilities, policy, mask, partial_survival)
            p50, p90, rung_rates = policy_latency_shape(y, probabilities, policy, mask)
            closes = "/".join(f"r{rung}:{rate:.0%}" for rung, rate in enumerate(rung_rates))
            print(
                f"    {name + '=' + str(policy):>20} {split:>8} {fpr:>8.1%} {cap_rate:>8.1%} "
                f"{mean_eou:>6.0f}ms {p50:>6.0f}ms {p90:>6.0f}ms  {closes}"
            )

    print("    optimized on fit:")
    for budget, row in best_policies(y, probabilities, fit, partial_survival).items():
        if row is None:
            print(f"      FPR <= {budget:.0%}: unreachable")
            continue
        _, _, policy = row
        fit_rates = policy_rates(y, probabilities, policy, fit, partial_survival)
        holdout_rates = policy_rates(y, probabilities, policy, ~fit, partial_survival) if (~fit).any() else None
        print(
            f"      FPR <= {budget:.0%}: {policy}  fit={fit_rates[0]:.1%}/{fit_rates[1]:.1%}/{fit_rates[2]:.0f}ms"
            + (
                f"  holdout={holdout_rates[0]:.1%}/{holdout_rates[1]:.1%}/{holdout_rates[2]:.0f}ms"
                if holdout_rates
                else ""
            )
        )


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
        "--policy-sweep",
        action="store_true",
        help="score the real three-rung ladder and sweep 125k per-rung threshold schedules",
    )
    ap.add_argument(
        "--condition",
        choices=tuple(CONDITIONS),
        help="score only one channel condition (useful when iterating on policy candidates)",
    )
    ap.add_argument(
        "--partial-rung-survival",
        nargs=3,
        type=float,
        metavar=("R0", "R1", "R2"),
        default=(1.0, 1.0, 1.0),
        help="probability an acoustic pause that reached the first commit survives to each rung",
    )
    ap.add_argument(
        "--holdout",
        type=float,
        default=0.0,
        help="fraction of RECORDINGS used to fit the threshold; the rest scores it unseen",
    )
    ap.add_argument("--lead-ms", type=int, default=0, help="trailing silence granted before the decision")
    ap.add_argument(
        "--candidate",
        action="append",
        default=[],
        help="score an extra schedule as a control, e.g. 0.97,0.96,0.65; repeatable",
    )
    args = ap.parse_args()

    det = EndOfUtteranceDetector(args.model)
    if args.ru_cache_dir:
        clips = asyncio.run(corpus.build_or_load(args.ru_cache_dir, args.ru_audio_dir))
        source = f"ru-self-labelled ({'recorded' if args.ru_audio_dir else 'tts'})"
    elif args.data_dir:
        clips = load_clips(sorted(Path(args.data_dir).glob("*.parquet")), args.lang, args.synthetic, args.cap)
        source = f"lang={args.lang} synthetic={args.synthetic}"
    else:
        raise SystemExit("Pass --data-dir (pipecat eval set) or --ru-cache-dir (self-labelling RU corpus)")
    y = np.array([c for _, c in clips])
    print(f"{source}  n={len(clips)}  complete={y.mean():.0%}\n")
    sources = corpus.recordings(args.ru_cache_dir) if args.holdout and args.ru_cache_dir else None
    if args.holdout and sources is None:
        raise SystemExit("--holdout needs --ru-cache-dir (recording ids come from its manifest)")

    if args.silence_sweep:
        silence_sweep(det, clips, y, CONDITIONS["via-8k"])
        return
    if args.policy_sweep:
        if args.lead_ms:
            raise SystemExit("--policy-sweep owns its rung leads; do not combine it with --lead-ms")
        survival = tuple(args.partial_rung_survival)
        if (
            survival[0] != 1.0
            or any(not 0 <= value <= 1 for value in survival)
            or list(survival) != sorted(survival, reverse=True)
        ):
            raise SystemExit("--partial-rung-survival must be non-increasing probabilities beginning with 1")
        conditions = {args.condition: CONDITIONS[args.condition]} if args.condition else CONDITIONS
        for condition, transform in conditions.items():
            print(f"\n[{condition} policy ladder]")
            policy_report(
                det,
                clips,
                y,
                transform,
                sources,
                args.holdout,
                survival,
                [parse_schedule(spec) for spec in args.candidate],
            )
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
