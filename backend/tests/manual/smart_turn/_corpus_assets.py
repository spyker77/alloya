import asyncio
import json
import math
import shutil
import tarfile
import time
from collections import Counter
from pathlib import Path

import numpy as np

from tests.manual._speechkit_probe import to_wav
from tests.manual._voice_sound import normalized_words
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.smart_turn import _corpus as corpus
from tests.manual.smart_turn import _el_holdout as holdout
from tests.manual.smart_turn import _holdout_diagnostics as diagnostics

VERIFY_CONCURRENCY = 4
MAX_SOURCE_SECONDS = 45
PILOT_MIN_CRITICAL_RATE = 0.9
VARIANTS = (*diagnostics.CONDITIONS, "quiet-16k")


def critical_words(text: str, requirements: list[list[str]]) -> bool:
    heard = normalized_words(text)
    return bool(requirements) and all(
        any(
            any(heard[index : index + len(tokens)] == tokens for index in range(len(heard) - len(tokens) + 1))
            for tokens in (normalized_words(term) for term in alternatives)
            if tokens
        )
        for alternatives in requirements
    )


def valid_timings(words: list[tuple[str, float]], duration_ms: float) -> bool:
    times = [end for _, end in words]
    return bool(times) and all(
        math.isfinite(end) and 0 < end <= duration_ms and (index == 0 or end > times[index - 1])
        for index, end in enumerate(times)
    )


def source_audio(root: Path, attempt: dict) -> bytes:
    raw = (root / "attempts" / attempt["id"] / "source.pcm").read_bytes()
    if holdout.digest(raw) != attempt["pcm_sha256"]:
        raise ValueError("Corpus analysis source changed")
    master = (root / "attempts" / attempt["id"] / "response.bin").read_bytes()
    if holdout.digest(master) != attempt["response_sha256"]:
        raise ValueError("Corpus lossless master changed")
    return raw


def reuse(root: Path, cache: Path) -> None:
    manifest, original = holdout.load_frozen(root), holdout.load_frozen(cache)
    holdout.require_source(manifest)
    if manifest["output_format"] != original["output_format"]:
        raise ValueError("Cached master format differs")
    cached = {row["id"]: row for row in holdout.attempt_results(cache, original)}
    for attempt in manifest["attempts"]:
        row = cached.get(attempt["id"])
        if row is None or row["status"] == "unstarted":
            continue
        if (
            row["status"] != "synthesized"
            or row.get("charged_credits") is None
            or any(row[key] != attempt[key] for key in ("request", "case", "voice", "voice_id"))
        ):
            raise ValueError("Cached paid request is uncertain or differs")
        source_audio(cache, row)
        target = root / "attempts" / attempt["id"]
        target.mkdir(parents=True)
        for name in ("response.bin", "source.pcm", "started.json"):
            shutil.copyfile(cache / "attempts" / row["id"] / name, target / name)
        result = json.loads((cache / "attempts" / row["id"] / "result.json").read_bytes())
        holdout.write_json(
            target / "result.json",
            {
                **result,
                "cache_origin": {
                    "root": str(cache.resolve()),
                    "frozen_sha256": holdout.digest((cache / "frozen.json").read_bytes()),
                },
            },
        )


def variants(root: Path, manifest: dict, attempt: dict, scenes: dict) -> list[dict]:
    audio = mixer.pcm_to_float(source_audio(root, attempt))
    beds = diagnostics.noise_beds(audio, scenes, attempt["id"])
    rows = []
    for name in VARIANTS:
        if name == "quiet-16k":
            transformed = audio * 10 ** (diagnostics.QUIET_GAIN_DB / 20)
            metadata = {"condition": name, "gain_db": diagnostics.QUIET_GAIN_DB}
        else:
            transformed, metadata = diagnostics.condition_audio(audio, name, beds)
        raw = mixer.float_to_pcm(transformed)
        rows.append(
            {
                **metadata,
                "pcm_sha256": holdout.digest(raw),
                "samples": len(raw) // 2,
                "sample_rate": corpus.SAMPLE_RATE,
                "source_pcm_sha256": attempt["pcm_sha256"],
                "noise_sources": manifest["noise"],
                "seed_key": f"el-holdout:{attempt['id']}",
            }
        )
    return rows


async def verify(root: Path) -> bool:
    manifest = holdout.load_frozen(root)
    holdout.require_source(manifest)
    directory = root / "verification"
    directory.mkdir(exist_ok=True)
    instrument = directory / "instrument.json"
    identity = {
        "frozen_sha256": holdout.digest((root / "frozen.json").read_bytes()),
        "analysis_source_sha256": manifest["source"],
        "recognizer": "_corpus.py:transcribe_words (Yandex SpeechKit, ru-RU, normalization disabled)",
        "concurrency": VERIFY_CONCURRENCY,
        "replacement_retries": 0,
        "pilot_min_critical_rate": PILOT_MIN_CRITICAL_RATE,
        "variants": VARIANTS,
    }
    if instrument.exists():
        if json.loads(instrument.read_bytes()) != json.loads(json.dumps(identity)):
            raise ValueError("Corpus verification instrument changed")
    else:
        holdout.write_json(instrument, identity)
    scenes = {}
    for name, source in manifest["noise"].items():
        path = Path(source["path"])
        if holdout.digest(path.read_bytes()) != source["sha256"]:
            raise ValueError("Corpus noise source changed")
        scenes[name] = mixer.load_scene(path.parent, name)
    semaphore = asyncio.Semaphore(VERIFY_CONCURRENCY)

    async def recognize(attempt: dict) -> dict:
        target = directory / attempt["id"]
        if target.exists():
            path = target / "result.json"
            if path.exists():
                saved = json.loads(path.read_bytes())
                if any(saved[key] != attempt[key] for key in ("id", "case", "voice")):
                    raise ValueError("Cached corpus verification identity changed")
                if attempt["status"] == "synthesized":
                    source_audio(root, attempt)
                    if saved["pcm_sha256"] != attempt["pcm_sha256"]:
                        raise ValueError("Cached corpus recognition input changed")
                return saved
            if (target / "started.json").exists():
                return {"id": attempt["id"], "status": "uncertain", "case": attempt["case"], "voice": attempt["voice"]}
        target.mkdir(exist_ok=True)
        row = {
            "id": attempt["id"],
            "status": attempt["status"],
            "case": attempt["case"],
            "voice": attempt["voice"],
            "model": attempt["request"]["model_id"],
        }
        if attempt["status"] == "synthesized":
            async with semaphore:
                holdout.require_source(manifest)
                raw = source_audio(root, attempt)
                seconds = len(raw) / (2 * corpus.SAMPLE_RATE)
                row.update({"seconds": seconds, "pcm_sha256": holdout.digest(raw)})
                if not 0 < seconds <= MAX_SOURCE_SECONDS or not np.any(mixer.pcm_to_float(raw)):
                    raise ValueError("Invalid source duration or silent master")
                holdout.write_json(
                    target / "started.json", {"at": holdout.utc_now(), "pcm_sha256": holdout.digest(raw)}
                )
                try:
                    words = await corpus.transcribe_words(raw)
                    text = " ".join(word for word, _ in words)
                    row.update(
                        {
                            "status": "recognized",
                            "heard": text,
                            "words": words,
                            "timings_valid": valid_timings(words, seconds * 1000),
                            "script_exact": normalized_words(text) == normalized_words(attempt["case"]["text"]),
                            "critical_verified": critical_words(text, attempt["case"]["critical"]),
                        }
                    )
                    row["label_verified"] = row["script_exact"] and row["timings_valid"]
                except Exception as exc:
                    row.update({"status": "recognition_failed", "error_type": type(exc).__name__})
                row["variants"] = variants(root, manifest, attempt, scenes)
        holdout.write_json(target / "result.json", row)
        print(f"{attempt['id']}: {row['status']}, critical={row.get('critical_verified', 'unknown')}", flush=True)
        return row

    rows = await asyncio.gather(*(recognize(row) for row in holdout.attempt_results(root, manifest)))
    heard = [row for row in rows if row["status"] == "recognized"]
    by_voice = {
        voice: {
            "planned": sum(row.get("voice") == voice for row in rows),
            "critical_verified": sum(row.get("voice") == voice and row.get("critical_verified", False) for row in rows),
        }
        for voice in manifest["voices"]
    }
    passed = (
        len(heard) == len(rows)
        and all(row["timings_valid"] for row in heard)
        and sum(row["critical_verified"] for row in heard) >= len(rows) * PILOT_MIN_CRITICAL_RATE
        and all(row["critical_verified"] >= row["planned"] * PILOT_MIN_CRITICAL_RATE for row in by_voice.values())
    )
    holdout.write_json(
        directory / f"summary-{time.time_ns()}.json",
        {
            "at": holdout.utc_now(),
            "frozen_sha256": identity["frozen_sha256"],
            "planned": len(rows),
            "status_counts": dict(Counter(row["status"] for row in rows)),
            "script_exact": sum(row.get("script_exact", False) for row in rows),
            "critical_verified": sum(row.get("critical_verified", False) for row in rows),
            "by_voice": by_voice,
            "pilot_passed": passed,
            "limitations": [
                "Independent model recognition, not human ground truth",
                "Variants are reproducible recipes/hashes, not recognition or conversation passes",
                "Exact script/timing match is necessary for automatic cut labels",
                "Calibration and validation assignments never change after inspection",
                "No naturalness ranking, EOU tuning or runtime filter promotion",
            ],
        },
    )
    print(
        f"Verified {len(heard)}/{len(rows)}; critical {sum(row.get('critical_verified', False) for row in rows)}; pilot_passed={passed}",
        flush=True,
    )
    return passed


def render_variant(root: Path, attempt_id: str, condition: str, target: Path) -> None:
    if condition not in VARIANTS:
        raise ValueError("Unknown corpus variant")
    manifest = holdout.load_frozen(root)
    attempt = next(row for row in holdout.attempt_results(root, manifest) if row["id"] == attempt_id)
    verified = json.loads((root / "verification" / attempt_id / "result.json").read_bytes())
    expected = next(row for row in verified["variants"] if row["condition"] == condition)
    scenes = {}
    for name, source in manifest["noise"].items():
        bundled = root / "dependencies" / f"{name}_16k.zip"
        path = bundled if bundled.is_file() else Path(source["path"])
        if holdout.digest(path.read_bytes()) != source["sha256"]:
            raise ValueError("Corpus noise source changed")
        scenes[name] = mixer.load_scene(path.parent, name)
    audio = mixer.pcm_to_float(source_audio(root, attempt))
    if condition == "quiet-16k":
        transformed = audio * 10 ** (diagnostics.QUIET_GAIN_DB / 20)
    else:
        beds = diagnostics.noise_beds(audio, scenes, attempt_id)
        transformed, _ = diagnostics.condition_audio(audio, condition, beds)
    raw = mixer.float_to_pcm(transformed)
    if holdout.digest(raw) != expected["pcm_sha256"]:
        raise ValueError("Corpus variant reproduction changed")
    with target.open("xb") as stream:
        stream.write(to_wav(raw, 1, corpus.SAMPLE_RATE))


def archive(root: Path, backup: Path) -> None:
    repository = holdout.ROOT if (holdout.ROOT / "AGENTS.md").is_file() else holdout.BACKEND_ROOT
    if backup.resolve().is_relative_to(repository.resolve()) or backup.resolve().is_relative_to(root.resolve()):
        raise ValueError("Corpus backup must be outside the repository and corpus")
    inventory = {}
    paths = {path.relative_to(root).as_posix(): path for path in sorted(root.rglob("*")) if path.is_file()}
    if (root / "frozen.json").exists():
        for name, source in holdout.load_frozen(root)["noise"].items():
            path = Path(source["path"])
            if holdout.digest(path.read_bytes()) != source["sha256"]:
                raise ValueError("Corpus backup noise dependency changed")
            paths[f"dependencies/{name}_16k.zip"] = path
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("Corpus backup cannot follow symlinks")
    for name, path in paths.items():
        inventory[name] = holdout.digest(path.read_bytes())
    with backup.open("xb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as bundle:
        for name, path in paths.items():
            bundle.add(path, arcname=name, recursive=False)
    with tarfile.open(backup, "r:gz") as bundle:
        for item in bundle:
            stream = bundle.extractfile(item)
            if stream is None or holdout.digest(stream.read()) != inventory.pop(item.name):
                raise ValueError("Corpus backup verification failed")
    if inventory:
        raise ValueError("Corpus backup is incomplete")
    holdout.write_json(
        backup.with_suffix(backup.suffix + ".json"),
        {
            "at": holdout.utc_now(),
            "source": str(root.resolve()),
            "files": len(paths),
            "bytes": backup.stat().st_size,
            "sha256": holdout.digest(backup.read_bytes()),
            "restore_verified": True,
            "off_device": False,
        },
    )
