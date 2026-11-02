import hashlib
import io
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from src.handlers.call_helpers.pcm_audio import PcmResampler, lin2ulaw, ulaw2lin
from src.handlers.call_helpers.telephony.caller_presence import HOP, CallerFeatures

RATE = 8000
ACTIVITY_FLOOR = 80 / 32768


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_asset(root: Path, asset: dict) -> bytes:
    path = root / asset["path"]
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Asset must remain within the data root")
    data = path.read_bytes()
    if digest(data) != asset["sha256"]:
        raise ValueError(f"Asset hash mismatch: {asset['path']}")
    return data


def validation_sources(root: Path, sources: list[dict]) -> dict[str, np.ndarray]:
    loaded = {}
    for source in sources:
        with wave.open(io.BytesIO(read_asset(root, source)), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, source["rate"]):
                raise ValueError("Validation source format changed")
            raw = audio.readframes(audio.getnframes())
        if digest(raw) != source["pcm_sha256"] or source["id"] in loaded:
            raise ValueError("Validation source identity changed")
        resampler = PcmResampler(source["rate"], RATE)
        step = source["rate"] // 50 * 2
        pcm = b"".join(resampler.push(raw[i : i + step]) for i in range(0, len(raw), step))
        if digest(pcm) != source["resampled_sha256"]:
            raise ValueError("Validation resampling changed")
        samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        loaded[source["id"]] = samples[: len(samples) // HOP * HOP]
    return loaded


def compose_validation(row: dict, sources: dict[str, np.ndarray]) -> tuple[bytes, bytes, list[dict]]:
    recipe = row["composition"]
    count, onset = recipe["samples"], recipe["caller_start_sample"]
    caller = sources[row["source_id"]]
    carrier = sources[row["reference_source_id"]]
    if not len(caller) or not len(carrier) or count % HOP or not 0 <= onset < count - len(caller):
        raise ValueError("Invalid validation composition")
    reference = np.zeros(count, np.float32)
    for start in range(0, count, len(carrier) + recipe["reference_gap_samples"]):
        length = min(len(carrier), count - start)
        reference[start : start + length] = carrier[:length] * recipe["reference_gain"]
    for start, end in recipe["clear_intervals"]:
        if not 0 <= start < end <= count:
            raise ValueError("Invalid reference clear interval")
        reference[start:end] = 0
    echo = np.zeros(count, np.float64)
    for delay, gain in recipe["echo_taps"]:
        if not 0 <= delay < count:
            raise ValueError("Invalid echo delay")
        echo[delay:] += reference[: count - delay].astype(np.float64) * gain
    for change in recipe.get("echo_path_changes", []):
        start, end = change["start_sample"], change["end_sample"]
        if not 0 <= start < end <= count:
            raise ValueError("Invalid echo path interval")
        changed = np.zeros(count, np.float64)
        for delay, gain in change["taps"]:
            if not 0 <= delay < count:
                raise ValueError("Invalid echo path delay")
            changed[delay:] += reference[: count - delay].astype(np.float64) * gain
        echo[start:end] = changed[start:end]
    echo = echo.astype(np.float32) * recipe["echo_gain"]
    echo[recipe["gain_switch_sample"] :] *= recipe["gain_after"]
    raw = np.rint(echo * 32768).clip(-32768, 32767).astype("<i2").tobytes()
    user = np.frombuffer(ulaw2lin(lin2ulaw(raw)), "<i2").astype(np.float32) / 32768
    intervals = []
    if recipe["caller_gain"]:
        user[onset : onset + len(caller)] += caller * recipe["caller_gain"]
        active = np.flatnonzero(activity(caller))
        if not len(active):
            raise ValueError("Missing caller source activity")
        intervals = [{"start_sample": onset + int(active[0]) * HOP, "end_sample": onset + (int(active[-1]) + 1) * HOP}]
    if abs(user).max() >= 1:
        raise ValueError("Validation composition clips")
    previous_end = 0
    for segment in recipe.get("input_segments", []):
        start, end = segment["start_sample"], segment["end_sample"]
        if not previous_end <= start < end <= count or not 0 < segment["clip_amplitude"] <= 1 or segment["gain"] <= 0:
            raise ValueError("Invalid input segment")
        previous_end = end
        samples = np.clip(user[start:end] * segment["gain"], -segment["clip_amplitude"], segment["clip_amplitude"])
        raw = np.rint(samples * 32768).clip(-32768, 32767).astype("<i2").tobytes()
        match segment["codec"]:
            case "pcm":
                pass
            case "ulaw":
                raw = ulaw2lin(lin2ulaw(raw))
            case "alaw":
                encoded = subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "s16le",
                        "-ar",
                        str(RATE),
                        "-ac",
                        "1",
                        "-i",
                        "pipe:0",
                        "-f",
                        "alaw",
                        "pipe:1",
                    ],
                    input=raw,
                    capture_output=True,
                    check=True,
                ).stdout
                raw = subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "alaw",
                        "-ar",
                        str(RATE),
                        "-ac",
                        "1",
                        "-i",
                        "pipe:0",
                        "-f",
                        "s16le",
                        "pipe:1",
                    ],
                    input=encoded,
                    capture_output=True,
                    check=True,
                ).stdout
            case _:
                raise ValueError("Unknown validation codec")
        if len(raw) != (end - start) * 2:
            raise ValueError("Codec changed input duration")
        user[start:end] = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    pcm = [np.rint(samples * 32768).clip(-32768, 32767).astype("<i2").tobytes() for samples in (user, reference)]
    return pcm[0], pcm[1], intervals


def load_sources(root: Path, sources: list[dict]) -> dict[str, np.ndarray]:
    loaded = {}
    for source in sources:
        if source["id"] in loaded:
            raise ValueError(f"Duplicate source: {source['id']}")
        raw = read_asset(root, source)
        if len(raw) % 2:
            raise ValueError("PCM16 source has incomplete samples")
        resampler = PcmResampler(source["rate"], RATE)
        step = source["rate"] // 50 * 2
        pcm = b"".join(resampler.push(raw[i : i + step]) for i in range(0, len(raw), step))
        if digest(pcm) != source["resampled_sha256"]:
            raise ValueError(f"Resampled source mismatch: {source['id']}")
        loaded[source["id"]] = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    return loaded


def activity(audio: np.ndarray) -> np.ndarray:
    count = len(audio) // HOP
    return np.sqrt(np.mean(audio[: count * HOP].reshape(count, HOP) ** 2, axis=1)) > ACTIVITY_FLOOR


def render(row: dict, sources: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    from scipy.signal import lfilter  # noqa: PLC0415

    count = row["samples"]
    caller = np.zeros(count, np.float32)
    reference = np.zeros(count, np.float32)
    target = np.zeros(count, bool)
    for placement in row["placements"]:
        start = placement["sample"]
        audio = sources[placement["source_id"]]
        channel = placement["channel"]
        if channel not in ("caller", "reference") or start < 0 or start + len(audio) > count:
            raise ValueError("Invalid source placement")
        destination = caller if channel == "caller" else reference
        destination[start : start + len(audio)] += audio * placement["gain"]
        if channel == "caller" and placement["gain"] > 0:
            voiced = np.repeat(activity(audio), HOP)
            target[start : start + len(voiced)] |= voiced
    delay = row["echo"]["delay_samples"]
    shifted = np.zeros(count, np.float32)
    if delay == 0:
        shifted[:] = reference
    elif 0 < delay < count:
        shifted[delay:] = reference[:-delay]
    else:
        raise ValueError("Invalid echo delay")
    echo = lfilter(row["echo"]["filter"], [1], shifted).astype(np.float32)
    echo *= row["echo"]["gain"]
    echo[row["echo"]["gain_switch_sample"] :] *= row["echo"]["gain_after"]
    if row["echo"]["codec"]:
        raw = np.rint(echo * 32768).clip(-32768, 32767).astype("<i2").tobytes()
        echo = np.frombuffer(ulaw2lin(lin2ulaw(raw)), "<i2").astype(np.float32) / 32768
    noise = np.random.default_rng(row["seed"]).normal(0, row["noise_std"], count).astype(np.float32)
    user = echo + caller + noise
    if abs(user).max() >= 1:
        raise ValueError("Composed source clips")
    for name, audio in (("input", user), ("reference", reference), ("caller", caller), ("echo", echo)):
        if digest(audio.tobytes()) != row["hashes"][name]:
            raise ValueError(f"Composition hash mismatch: {row['id']} {name}")
    return user, reference, target.reshape(-1, HOP).any(axis=1)


def paired_features(user: np.ndarray, reference: np.ndarray) -> np.ndarray:
    if len(user) != len(reference) or len(user) % HOP:
        raise ValueError("Paired audio must contain equal complete frames")
    owner = CallerFeatures()
    rows = []
    for start in range(0, len(user), HOP):
        owner.reference(reference[start : start + HOP])
        rows.append(owner.observe(user[start : start + HOP]))
    return np.asarray(rows)


def capture_audio(root: Path, capture: dict) -> tuple[list[dict], dict[str, np.ndarray]]:
    metadata = json.loads(read_asset(root, capture["metadata"]))
    if not metadata["boot_id"] or metadata["ended_ns"] <= metadata["started_ns"]:
        raise ValueError("Capture lost timing or audio")
    data = {}
    for kind, asset in capture["streams"].items():
        raw = read_asset(root, asset)
        expected = metadata["streams"][kind]
        if len(raw) != expected["bytes"] or digest(raw) != expected["sha256"]:
            raise ValueError("Capture metadata does not match audio")
        events = [event for event in metadata["events"] if event["kind"] == kind]
        offset = 0
        previous = -1
        for event in events:
            if event["offset"] != offset or event["bytes"] != HOP * 2 or event["at_ns"] < previous:
                raise ValueError("Capture frames are incomplete or unordered")
            offset += event["bytes"]
            previous = event["at_ns"]
        if offset != len(raw):
            raise ValueError("Capture frame coverage is incomplete")
        data[kind] = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    return sorted(metadata["events"], key=lambda event: event["at_ns"]), data


def capture_features(events: list[dict], data: dict[str, np.ndarray], user: np.ndarray) -> np.ndarray:
    owner = CallerFeatures()
    rows = []
    for event in events:
        start = event.get("offset", 0) // 2
        if event["kind"] == "bridge_native":
            owner.reference(data["bridge_native"][start : start + HOP])
        elif event["kind"] == "bridge_raw":
            rows.append(owner.observe(user[start : start + HOP]))
    return np.asarray(rows)


def training_data(root: Path, recipe: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    sources = load_sources(root, recipe["sources"])
    original = []
    measured = []
    for row in recipe["compositions"]:
        if row["split"] != "train":
            raise ValueError("Only training compositions may fit model weights")
        user, reference, labels = render(row, sources)
        original.append((paired_features(user, reference)[::3], labels[::3]))
    for capture in recipe["codec_captures"]:
        events, data = capture_audio(root, capture)
        clean = np.zeros_like(data["bridge_raw"])
        target = np.zeros(len(clean) // HOP, bool)
        for placement in capture["placements"]:
            start = placement["start_sample"]
            audio = sources[placement["source_id"]]
            count = min(len(audio), len(clean) - start)
            if count != placement["used_samples"] or start % HOP:
                raise ValueError("Codec composition placement changed")
            clean[start : start + count] += audio[:count] * 0.6
            mask = activity(audio[:count])
            target[start // HOP : start // HOP + len(mask)] |= mask
        for gain in (0, 1, 0.25):
            user = data["bridge_raw"] + clean * gain
            if abs(user).max() >= 1:
                raise ValueError("Codec composition clips")
            labels = target if gain else np.zeros_like(target)
            measured.append((capture_features(events, data, user)[::3], labels[::3]))
    x0 = np.concatenate([x for x, _ in original])
    y0 = np.concatenate([y for _, y in original])
    x1 = np.concatenate([x for x, _ in measured])
    y1 = np.concatenate([y for _, y in measured])
    return np.r_[x0, x1], np.r_[y0, y1], np.r_[np.ones(len(y0)), np.full(len(y1), len(y0) / len(y1))]
