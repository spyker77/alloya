import argparse
import json
from enum import StrEnum
from pathlib import Path

import numpy as np
import onnxruntime as ort

from src.handlers.call_helpers.audio_denoise import build_noise_suppressor
from src.handlers.call_helpers.caller_vad import APM_CHUNK_MS, CallerVad, VadEvent
from src.handlers.call_helpers.telephony.caller_presence import HOP, CallerFeatures

from ._data import RATE, compose_validation, digest, read_asset, validation_sources


class Independence(StrEnum):
    RECORDING = "recording"
    VOICE = "voice"


def verify_independence(sources: list[dict], seen: list[dict], mode: Independence) -> None:
    fields = (
        ("sha256", "pcm_sha256", "resampled_sha256", "voice")
        if mode is Independence.VOICE
        else ("sha256", "pcm_sha256", "resampled_sha256")
    )
    for field in fields:
        old = {row[field] for row in seen if row.get(field)}
        overlaps = {row[field] for row in sources if row.get(field)} & old
        if overlaps:
            raise ValueError(f"Validation overlaps inspected {field}: {sorted(overlaps)}")


def score_events(starts: list[int], intervals: list[dict], max_delay_ms: int) -> dict:
    delays = []
    for interval in intervals:
        start, end = interval["start_sample"], interval["end_sample"]
        if not 0 <= start < end:
            raise ValueError("Invalid caller interval")
        found = next((sample for sample in starts if start <= sample <= end), None)
        delays.append(None if found is None else (found - start) * 1000 / RATE)
    false_starts = [
        sample
        for sample in starts
        if not any(interval["start_sample"] <= sample <= interval["end_sample"] + RATE // 10 for interval in intervals)
    ]
    missed_or_late = sum(delay is None or delay > max_delay_ms for delay in delays)
    return {
        "passed": not false_starts and not missed_or_late,
        "false_starts_samples": false_starts,
        "delays_ms": delays,
        "missed_or_late": missed_or_late,
    }


def onset_events(probabilities: np.ndarray, threshold: float) -> list[int]:
    owner = CallerVad()
    starts = []
    for index, probability in enumerate(probabilities):
        if owner.observe(bool(probability >= threshold), 20) is VadEvent.SPEECH_STARTED:
            starts.append((index + 1) * HOP)
    return starts


def false_presence_runs(probabilities: list[float], threshold: float, intervals: list[dict]) -> list[int]:
    run = 0
    false = []
    for index, probability in enumerate(probabilities):
        sample = (index + 1) * HOP
        negative = not any(row["start_sample"] <= sample <= row["end_sample"] + RATE // 10 for row in intervals)
        run = run + 1 if negative and probability >= threshold else 0
        if run == 3:
            false.append(sample)
    return false


def evaluate_recording(row: dict, root: Path, session: ort.InferenceSession, threshold: float) -> dict:
    user = read_asset(root, row["input"])
    reference = read_asset(root, row["reference"])
    if not user or len(user) != len(reference) or len(user) % (HOP * 2):
        raise ValueError("Validation recording must contain paired complete frames")
    count = len(user) // 2
    if count < RATE * 2 or any(
        not 0 <= interval["start_sample"] < interval["end_sample"] <= count - RATE * 2 for interval in row["intervals"]
    ):
        raise ValueError("Validation requires covered caller intervals and two seconds of negative tail")
    features = CallerFeatures()
    suppressor = build_noise_suppressor()
    owner = CallerVad()
    probabilities = []
    starts = []
    negative_speech_ms = longest_negative_speech_ms = 0
    for start in range(0, len(user), HOP * 2):
        raw = user[start : start + HOP * 2]
        features.reference(np.frombuffer(reference[start : start + HOP * 2], "<i2").astype(np.float32) / 32768)
        values = features.observe(np.frombuffer(raw, "<i2").astype(np.float32) / 32768)
        probability = float(session.run(None, {"input": values[None, :]})[1][0, 1])
        probabilities.append(probability)
        _, voice = suppressor.process_with_voice(raw)
        for index, is_speech in enumerate(voice):
            was_speaking = owner.speaking
            event = owner.observe(
                probability >= threshold or (owner.speaking and not owner.speculated and is_speech), APM_CHUNK_MS
            )
            if event is VadEvent.SPEECH_STARTED:
                starts.append(start // 2 + HOP)
            sample = start // 2 + (index + 1) * RATE * APM_CHUNK_MS // 1000
            negative = not any(
                interval["start_sample"] <= sample <= interval["end_sample"] + RATE // 10
                for interval in row["intervals"]
            )
            negative_speech_ms = negative_speech_ms + APM_CHUNK_MS if negative and was_speaking else 0
            longest_negative_speech_ms = max(longest_negative_speech_ms, negative_speech_ms)
    presence_starts = onset_events(np.asarray(probabilities), threshold)
    presence_score = score_events(presence_starts, row["intervals"], row["max_delay_ms"])
    false_runs = false_presence_runs(probabilities, threshold, row["intervals"])
    presence_score["false_positive_runs_samples"] = false_runs
    presence_score["passed"] &= not false_runs
    bridge_score = score_events(starts, row["intervals"], row["max_delay_ms"])
    bridge_score["longest_negative_speech_ms"] = longest_negative_speech_ms
    bridge_score["passed"] &= not owner.speaking and longest_negative_speech_ms <= row["max_delay_ms"]
    return {
        "id": row["id"],
        "group": row["group"],
        "condition": row["condition"],
        "presence_events": presence_score,
        "bridge_events": bridge_score,
        "presence_starts": presence_starts,
        "bridge_starts": starts,
        "probabilities": probabilities,
        "bridge_still_speaking_at_end": owner.speaking,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    raw = args.manifest.read_bytes()
    manifest = json.loads(raw)
    if not manifest["sources"] or not manifest["recordings"]:
        raise ValueError("Validation bank is empty")
    model = args.model.read_bytes()
    if digest(model) != manifest["model_sha256"]:
        raise ValueError("Validation model differs from frozen plan")
    seen = json.loads(read_asset(args.data_root, manifest["seen_sources"]))
    verify_independence(manifest["sources"], seen, Independence(manifest["independence"]))
    sources = validation_sources(args.data_root, manifest["sources"])
    for row in manifest["recordings"]:
        user, reference, intervals = compose_validation(row, sources)
        if (
            user != read_asset(args.data_root, row["input"])
            or reference != read_asset(args.data_root, row["reference"])
            or intervals != row["intervals"]
        ):
            raise ValueError("Validation composition does not match declared source lineage")
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
    rows = []
    (args.output / "manifest.json").write_bytes(raw)
    for recording in manifest["recordings"]:
        row = evaluate_recording(recording, args.data_root, session, manifest["threshold"])
        rows.append(row)
        (args.output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({key: value for key, value in row.items() if key != "probabilities"}), flush=True)
    summary = {
        "manifest_sha256": digest(raw),
        "model_sha256": digest(model),
        "recordings": len(rows),
        "groups": len({row["group"] for row in rows}),
        "presence_passed": sum(row["presence_events"]["passed"] for row in rows),
        "bridge_passed": sum(row["bridge_events"]["passed"] for row in rows),
        "scope": "Offline paired audio; synthetic variants are not independent speakers or physical PSTN",
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)
    if summary["presence_passed"] != len(rows) or summary["bridge_passed"] != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
