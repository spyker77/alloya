AUDIBLE_RMS = 500.0
RUN_GAP_S = 0.25


def audio_runs(
    heard: list[tuple[float, float]],
    floor: float = AUDIBLE_RMS,
    gap_s: float = RUN_GAP_S,
) -> list[tuple[float, float]]:
    runs: list[tuple[float, float]] = []
    start: float | None = None
    last: float | None = None
    for t, level in sorted(heard):
        if level < floor:
            continue
        if start is None or (last is not None and t - last > gap_s):
            if start is not None and last is not None:
                runs.append((start, last))
            start = t
        last = t
    if start is not None and last is not None:
        runs.append((start, last))
    return runs


def longest_run_from(heard: list[tuple[float, float]], since: float) -> float:
    lengths = [end - start for start, end in audio_runs(heard) if start >= since]
    return max(lengths, default=0.0)


def first_audible_at(heard: list[tuple[float, float]], since: float, floor: float = AUDIBLE_RMS) -> float | None:
    return next((t for t, level in sorted(heard) if t >= since and level >= floor), None)
