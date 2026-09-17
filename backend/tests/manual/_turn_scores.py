import itertools

PAUSE_GRACE_S = 0.25
INJECTED_CLIP_GAP_S = 1.0
VERDICT_SEVERITY = {"PASS": 0, "n/a": 0, "EARLY": 1, "NO-OVERLAP": 1, "WARN": 1, "FAIL": 2, "ERROR": 2, "NO-REPLY": 2}
THRESHOLDS_MS = {
    "response_latency_ms": (1500, 3000),
    "barge_in_overlap_ms": (900, 1800),
    "injected_barge_overlap_ms": (900, 1800),
    "kb_reply_latency_ms": (2500, 3500),
}
PAUSE_METRICS = frozenset({"pause_audible_interruption", "pause_text_committed"})


def audio_after(rec: list[tuple[float, str]], since: float) -> list[float]:
    return sorted(t for t, k in rec if k == "audio" and t >= since)


def first_of(rec: list[tuple[float, str]], kind: str, since: float) -> float | None:
    xs = [t for t, k in rec if k == kind and t >= since]
    return min(xs) if xs else None


def score_response_latency(rec: list[tuple[float, str]], speech_end: float) -> int | None:
    first = first_of(rec, "audio", speech_end)
    return None if first is None else round((first - speech_end) * 1000)


def latency_series(rec: list[tuple[float, str]], marks: dict) -> list[int]:
    ends = sorted((v, k) for k, v in marks.items() if k.endswith(".speech_end"))
    injected_at = {t for t, k in rec if k == "^injected"}
    model_audio = sorted(t for t, k in rec if k == "audio" and t not in injected_at)
    out = []
    for i, (speech_end, _) in enumerate(ends):
        ceiling = ends[i + 1][0] if i + 1 < len(ends) else float("inf")
        first = next((t for t in model_audio if speech_end <= t < ceiling), None)
        if first is not None:
            out.append(round((first - speech_end) * 1000))
    return out


def rescued_turns(rec: list[tuple[float, str]], marks: dict) -> int:
    ends = sorted((v, k) for k, v in marks.items() if k.endswith(".speech_end"))
    injected_at = {t for t, k in rec if k == "^injected"}
    n = 0
    for i, (speech_end, _) in enumerate(ends):
        ceiling = ends[i + 1][0] if i + 1 < len(ends) else float("inf")
        window = [(t, t in injected_at) for t, k in rec if k == "audio" and speech_end <= t < ceiling]
        if window and all(inj for _, inj in window):
            n += 1
    return n


def score_early_response(rec: list[tuple[float, str]], speech_start: float, speech_end: float) -> int | None:
    xs = [t for t, k in rec if k == "audio" and speech_start <= t < speech_end]
    return None if not xs else round((speech_end - min(xs)) * 1000)


def first_drop(rec: list[tuple[float, str]], since: float) -> float | None:
    drops = [t for t in (first_of(rec, "user_on", since), first_of(rec, "queue_drop", since)) if t is not None]
    return min(drops) if drops else None


def score_barge_overlap(rec: list[tuple[float, str]], barge_start: float, audible_until: float) -> int | None:
    if audible_until <= barge_start:
        return None
    stopped = first_drop(rec, barge_start)
    end = audible_until if stopped is None else min(stopped, audible_until)
    return round(max(0.0, end - barge_start) * 1000)


def score_injected_barge(rec: list[tuple[float, str]], barge_start: float) -> tuple[int, str] | None:
    after = sorted(t for t, k in rec if k == "^injected" and t >= barge_start)
    if not after:
        return None
    clip_end = after[0]
    for t in after[1:]:
        if t - clip_end > INJECTED_CLIP_GAP_S:
            break
        clip_end = t
    stopped = first_drop(rec, barge_start)
    end = clip_end if stopped is None else min(stopped, clip_end)
    return round(max(0.0, end - barge_start) * 1000), ("audio-stop" if end == clip_end else "guard-drop")


def score_pause_audible(rec: list[tuple[float, str]], gap_start: float, speech_end: float) -> bool | None:
    if any(gap_start <= t <= speech_end + PAUSE_GRACE_S for t, k in rec if k == "audio"):
        return True
    return False if audio_after(rec, speech_end) else None


def score_pause_text_committed(texts: list[tuple[float, str, str]], gap_start: float, speech_end: float) -> bool:
    return any(
        gap_start <= t <= speech_end + PAUSE_GRACE_S and who == "assistant" and txt.strip() for t, who, txt in texts
    )


def score_kb_reply_latency(rec: list[tuple[float, str]], after_t: float) -> int | None:
    times = [after_t, *sorted(t for t, k in rec if k == "audio" and t > after_t)]
    if len(times) < 2:
        return None
    return round(max(b - a for a, b in itertools.pairwise(times)) * 1000)


def caller_turn_end(marks: dict[str, float]) -> float:
    return max((v for k, v in marks.items() if k.endswith((".speech_end", ".barge_start"))), default=0.0)


def replied(rec: list[tuple[float, str]], marks: dict[str, float]) -> bool:
    return bool(audio_after(rec, caller_turn_end(marks)))


def timeline(rec: list[tuple[float, str]], marks: dict[str, float]) -> str:
    events = sorted(rec + [(t, f"«{name}»") for name, t in marks.items()])
    if not events:
        return "    (nothing recorded)"
    base = events[0][0]
    rows = []
    for kind, group in itertools.groupby(events, key=lambda e: e[1]):
        ts = [t - base for t, _ in group]
        span = f"{ts[0]:6.2f}s" if len(ts) == 1 else f"{ts[0]:6.2f}s → {ts[-1]:6.2f}s  ×{len(ts)}"
        rows.append(f"    {span:<28}{kind}")
    return "\n".join(rows)


def grade(metric: str, value) -> str:
    if value is None:
        return "NO-REPLY" if metric in PAUSE_METRICS else "n/a"
    if metric == "response_latency_series":
        return "n/a" if not value else grade("response_latency_ms", max(value))
    if metric in PAUSE_METRICS:
        return "FAIL" if value else "PASS"
    if metric == "response_latency_ms" and value < 0:
        return "EARLY"
    if metric == "backchannel_kept_talking_ms":
        return "PASS" if value >= 1500 else "WARN" if value >= 600 else "FAIL"
    if metric == "barge_in_overlap_ms" and value < 0:
        return "NO-OVERLAP"
    ok, warn = THRESHOLDS_MS[metric]
    return "PASS" if value < ok else "WARN" if value < warn else "FAIL"
