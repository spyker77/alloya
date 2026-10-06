import hashlib
import json
import math
import os
import re
import subprocess
import time
from dataclasses import asdict
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import httpx
from dotenv import dotenv_values

from src.config import CONFIG, Config
from src.handlers.call_helpers.pcm_audio import resample_pcm16
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.smart_turn import _corpus as corpus

BACKEND_ROOT = Path(__file__).resolve().parents[3]
ROOT = BACKEND_ROOT.parent
API_URL = "https://api.elevenlabs.io/v1"
MODEL = "eleven_v4"
MAX_CLIPS = 96
MAX_CREDITS = 4000
BANK_MAX_CLIPS = 720
BANK_MAX_CREDITS = 75000
BANK_MODELS = (MODEL, "eleven_v4_turbo")
BANK_VOICES = frozenset(
    ("JBFqnCBsd6RMkjVDRZzb", "EXAVITQu4vr4xnSDxMaL", "IKne3meq5aSn9XLyUdCD", "pFZP5JQG7iQjIQuC4Bku")
)
RESERVATION_FACTOR = 1.25
TIMEOUT_SECONDS = 90.0
SETTLEMENT_WAIT_SECONDS = 30.0
SETTLEMENT_SAMPLES = 7
QUOTA_REFRESH_SECONDS = 60
VOICES = {
    "george": "JBFqnCBsd6RMkjVDRZzb",
    "sarah": "EXAVITQu4vr4xnSDxMaL",
    "charlie": "IKne3meq5aSn9XLyUdCD",
}
SETTINGS = {"stability": 0.5, "similarity_boost": 0.75, "speed": 1.0}
CHARGE_HEADERS = ("character-cost", "request-id", "history-item-id", "content-type")
PCM_CONTENT_TYPES = frozenset(("audio/pcm", "audio/x-pcm"))
QUOTA_FIELDS = (
    "tier",
    "status",
    "character_count",
    "character_limit",
    "can_extend_character_limit",
    "allowed_to_extend_character_limit",
    "max_credit_limit_extension",
    "current_overage",
    "next_character_count_reset_unix",
)
SOURCE_FILES = (
    "tests/manual/smart_turn/voice_corpus.py",
    "tests/manual/smart_turn/_el_holdout.py",
    "tests/manual/smart_turn/_corpus_assets.py",
    "tests/manual/smart_turn/_holdout_diagnostics.py",
    "tests/manual/smart_turn/_corpus.py",
    "tests/manual/smart_turn/_audio.py",
    "tests/manual/noise_bank/_mixer.py",
    "src/config.py",
    "src/handlers/call_helpers/constants.py",
    "src/handlers/call_helpers/caller_turn_engine.py",
    "src/handlers/call_helpers/pcm_audio.py",
    "src/ai/eou/detector.py",
    "src/ai/eou/whisper_features.py",
    "src/infrastructure/speechkit.py",
    "tests/manual/_speechkit_probe.py",
    "tests/manual/_voice_sound.py",
    "uv.lock",
)


class CorpusStageEnum(StrEnum):
    PILOT = "pilot"
    EXPANSION = "expansion"


def bank_attempts(plan: dict, stage: CorpusStageEnum, rates: dict[str, float]) -> list[dict]:
    if (
        plan["version"] != "russian-caller-bank-1"
        or len(plan["voices"]) != 4
        or set(plan["voices"].values()) != BANK_VOICES
    ):
        raise ValueError("Unknown caller bank or voice inventory")
    if any(not math.isfinite(rates[model]) or rates[model] <= 0 for model in BANK_MODELS):
        raise ValueError("Unknown character rate")
    cases = plan["cases"]
    if len(cases) != 150 or len({row["key"] for row in cases}) != 150 or len({row["text"] for row in cases}) != 150:
        raise ValueError("Caller bank requires 150 distinct cases")
    old = {row.text.casefold() for row in corpus.CALLER_HOLDOUT} | {
        text.casefold() for text in (*corpus.UTTERANCES, *corpus.DISFLUENT_UTTERANCES)
    }
    for case in cases:
        corpus.HoldoutGroup(case["group"])
        CorpusStageEnum(case["stage"])
        if (
            case["split"] not in ("calibration", "validation")
            or re.fullmatch(r"[a-z][a-z0-9_]{1,64}", case["key"]) is None
            or type(case["complete"]) is not bool
            or type(case["turbo"]) is not bool
            or not 10 <= len(case["text"]) <= 240
            or case["text"].casefold() in old
            or not case["critical"]
            or any(
                not alternatives or any(not term.strip() for term in alternatives) for alternatives in case["critical"]
            )
            or any(not case["text"].startswith(prefix) or prefix == case["text"] for prefix in case["prefixes"])
        ):
            raise ValueError("Invalid caller case or split")
    if sum(row["stage"] == CorpusStageEnum.PILOT for row in cases) != 20:
        raise ValueError("Caller bank requires 20 pilot cases")
    if sum(row["split"] == "validation" for row in cases) != 60:
        raise ValueError("Caller bank requires a fixed 90/60 split")
    attempts = []
    for case in cases:
        for voice, voice_id in plan["voices"].items():
            for model in BANK_MODELS if case["turbo"] else (MODEL,):
                key = f"{case['key']}-{voice}-{model}"
                attempts.append(
                    {
                        "id": key,
                        "case": case,
                        "voice": voice,
                        "voice_id": voice_id,
                        "text_sha256": digest(case["text"].encode()),
                        "reserved_credits": math.ceil(len(case["text"]) * max(rates[model], 1.0) * RESERVATION_FACTOR),
                        "request": {
                            "text": case["text"],
                            "model_id": model,
                            "language_code": "ru",
                            "voice_settings": SETTINGS,
                            "seed": int(digest(f"{case['key']}-{voice}".encode())[:8], 16),
                            "apply_text_normalization": "off",
                        },
                    }
                )
    if len(attempts) > BANK_MAX_CLIPS or sum(row["reserved_credits"] for row in attempts) > BANK_MAX_CREDITS:
        raise ValueError("Caller bank exceeds source/credit ceiling")
    return [row for row in attempts if row["case"]["stage"] == stage]


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def write_json(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def client() -> httpx.Client:
    key = os.environ.get("ELEVENLABS_API_KEY") or dotenv_values(ROOT / ".env").get("ELEVENLABS_API_KEY")
    if not key:
        raise ValueError("ElevenLabs credentials unavailable")
    return httpx.Client(timeout=TIMEOUT_SECONDS, headers={"xi-api-key": key}, follow_redirects=False)


def subscription(http: httpx.Client) -> dict:
    response = http.get(f"{API_URL}/user/subscription")
    response.raise_for_status()
    data = response.json()
    return {"at": utc_now(), **{key: data.get(key) for key in QUOTA_FIELDS}}


def require_quota(quota: dict, reservation: int) -> None:
    if (
        quota["status"] != "active"
        or quota["can_extend_character_limit"] is not False
        or quota["allowed_to_extend_character_limit"] is not False
        or quota["max_credit_limit_extension"] != 0
        or float(quota["current_overage"]["amount"]) != 0
    ):
        raise ValueError("Active included quota with explicitly disabled overage is required")
    count, limit = quota["character_count"], quota["character_limit"]
    if type(count) is not int or type(limit) is not int or not 0 <= count <= limit or limit - count < reservation:
        raise ValueError("Included credit budget unavailable")


def planned_attempts(rate: float) -> list[dict]:
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("Unknown character rate")
    attempts = []
    old = {text.casefold() for text in (*corpus.UTTERANCES, *corpus.DISFLUENT_UTTERANCES)}
    for index, case in enumerate(corpus.CALLER_HOLDOUT):
        if case.text.casefold() in old:
            raise ValueError("Holdout duplicates old calibration")
        for name, voice_id in VOICES.items():
            key = f"{index:03d}{name}"
            attempts.append(
                {
                    "id": key,
                    "case": asdict(case),
                    "voice": name,
                    "voice_id": voice_id,
                    "text_sha256": digest(case.text.encode()),
                    "reserved_credits": math.ceil(len(case.text) * max(rate, 1.0) * RESERVATION_FACTOR),
                    "request": {
                        "text": case.text,
                        "model_id": MODEL,
                        "language_code": "ru",
                        "voice_settings": SETTINGS,
                        "seed": int(digest(key.encode())[:8], 16),
                        "apply_text_normalization": "off",
                    },
                }
            )
    if len(attempts) > MAX_CLIPS or sum(row["reserved_credits"] for row in attempts) > MAX_CREDITS:
        raise ValueError("Frozen plan exceeds source/credit ceiling")
    return attempts


def freeze(
    root: Path,
    model_path: Path,
    plan_path: Path | None,
    stage: CorpusStageEnum | None,
    pilot_root: Path | None,
) -> None:
    if any(root.iterdir()):
        raise ValueError("Freeze requires an empty run directory")
    if tuple(CONFIG.EOU_RUNG_THRESHOLDS) != tuple(Config.model_fields["EOU_RUNG_THRESHOLDS"].default):
        raise ValueError("Diagnostics require shipped default thresholds")
    if not model_path.is_file():
        raise ValueError("Retained shipped EOU model unavailable")
    if (plan_path is None) != (stage is None):
        raise ValueError("Caller bank and explicit stage must be supplied together")
    plan = json.loads(plan_path.read_bytes()) if plan_path is not None else None
    if stage == CorpusStageEnum.EXPANSION:
        if pilot_root is None:
            raise ValueError("Expansion requires the retained pilot")
        pilot = load_frozen(pilot_root)
        summaries = sorted((pilot_root / "verification").glob("summary-*.json"))
        summary = json.loads(summaries[-1].read_bytes()) if summaries else {}
        if (
            pilot["stage"] != CorpusStageEnum.PILOT
            or pilot["source"] != {name: digest((BACKEND_ROOT / name).read_bytes()) for name in SOURCE_FILES}
            or pilot["eou"]["sha256"] != digest(model_path.read_bytes())
            or pilot["plan_sha256"] != digest(plan_path.read_bytes())
            or summary.get("frozen_sha256") != digest((pilot_root / "frozen.json").read_bytes())
            or summary.get("pilot_passed") is not True
        ):
            raise ValueError("Expansion requires a passing pilot of the exact plan")
    elif pilot_root is not None:
        raise ValueError("Pilot evidence only applies to expansion")
    with client() as http:
        response = http.get(f"{API_URL}/models")
        response.raise_for_status()
        models = {row["model_id"]: row for row in response.json() if row["model_id"] in BANK_MODELS}
        model = models[MODEL]
        if any(
            not row["can_do_text_to_speech"] or "ru" not in {language["language_id"] for language in row["languages"]}
            for row in models.values()
        ) or (plan is not None and set(models) != set(BANK_MODELS)):
            raise ValueError("ElevenLabs v4 Russian synthesis unavailable")
        rates = model["model_rates"]
        attempts = (
            planned_attempts(max(model["token_cost_factor"], rates["character_cost_multiplier"]))
            if plan is None
            else bank_attempts(
                plan,
                stage,
                {
                    name: max(row["token_cost_factor"], row["model_rates"]["character_cost_multiplier"])
                    for name, row in models.items()
                },
            )
        )
        quota = subscription(http)
        require_quota(quota, sum(row["reserved_credits"] for row in attempts))
        if (
            pilot_root is not None
            and sum(row["reserved_credits"] for row in pilot["attempts"])
            + sum(row["reserved_credits"] for row in attempts)
            > BANK_MAX_CREDITS
        ):
            raise ValueError("Combined stage reservations exceed credit ceiling")
        voices = {}
        for name, voice_id in (VOICES if plan is None else plan["voices"]).items():
            response = http.get(f"{API_URL}/voices/{voice_id}")
            response.raise_for_status()
            voice = response.json()
            if voice["category"] != "premade" or voice.get("sharing") is not None:
                raise ValueError("Only unsurcharged existing stock voices are allowed")
            voices[name] = {key: voice.get(key) for key in ("voice_id", "name", "category", "labels", "settings")}
    source = {}
    for name in SOURCE_FILES:
        path = BACKEND_ROOT / name
        raw = path.read_bytes()
        target = root / "source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        source[name] = digest(raw)
    if plan_path is not None:
        write_json(root / "plan.json", plan)
    scenes = {}
    for scene in ("STRAFFIC", "PRESTO"):
        path = mixer.DEMAND_DIR / f"{scene}_16k.zip"
        raw = path.read_bytes()
        if hashlib.md5(raw).hexdigest() != mixer.DEMAND_ARCHIVES[scene]:
            raise ValueError("Noise archive differs from published source")
        scenes[scene] = {"path": str(path), "sha256": digest(raw), "md5": mixer.DEMAND_ARCHIVES[scene]}
    manifest = {
        "version": "el-v4-russian-caller-holdout-1" if plan is None else plan["version"],
        "frozen_at": utc_now(),
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "dirty_diff_sha256": digest(subprocess.check_output(["git", "diff", "HEAD"], cwd=ROOT)),
        "source": source,
        "provider": "elevenlabs",
        "model": model,
        "models": models,
        "voices": voices,
        "output_format": "pcm_16000" if plan is None else "pcm_24000",
        "analysis_format": "pcm_16000",
        "stage": stage,
        "plan_sha256": digest(plan_path.read_bytes()) if plan_path is not None else None,
        "budget": {
            "max_clips": MAX_CLIPS if plan is None else BANK_MAX_CLIPS,
            "max_credits": MAX_CREDITS if plan is None else BANK_MAX_CREDITS,
            "reservation_factor": RESERVATION_FACTOR,
        },
        "quota_at_freeze": quota,
        "eou": {
            "declared_path": CONFIG.EOU_MODEL_PATH,
            "path": str(model_path.resolve()),
            "sha256": digest(model_path.read_bytes()),
            "thresholds": CONFIG.EOU_RUNG_THRESHOLDS,
        },
        "noise": scenes,
        "attempts": attempts,
        "limitations": [
            "Author-written synthetic holdout; no independent native-Russian author or human labels",
            "Stock voice language/accent labels are not Russian",
            "Written fillers do not establish realistic hesitation",
            "Quiet sources use a diagnostic -12 dB gain, not verified whisper synthesis",
            "No naturalness, human, PSTN, VAD admission or full-conversation certification",
        ],
    }
    write_json(root / "frozen.json", manifest)
    (root / "frozen.sha256").write_text(digest((root / "frozen.json").read_bytes()) + "\n")
    print(
        f"Frozen {len(attempts)} attempts; reservation {sum(row['reserved_credits'] for row in attempts)}/{manifest['budget']['max_credits']} credits",
        flush=True,
    )


def load_frozen(root: Path) -> dict:
    raw = (root / "frozen.json").read_bytes()
    if digest(raw) != (root / "frozen.sha256").read_text().strip():
        raise ValueError("Frozen manifest changed")
    return json.loads(raw)


def require_source(manifest: dict) -> None:
    for name, expected in manifest["source"].items():
        if digest((BACKEND_ROOT / name).read_bytes()) != expected:
            raise ValueError(f"Frozen source changed: {name}")


def attempt_results(root: Path, manifest: dict) -> list[dict]:
    results = []
    for attempt in manifest["attempts"]:
        directory = root / "attempts" / attempt["id"]
        path = directory / "result.json"
        result = (
            json.loads(path.read_text())
            if path.exists()
            else {"status": "uncertain" if directory.exists() else "unstarted"}
        )
        results.append({**attempt, **result})
    return results


def generate(root: Path) -> None:
    manifest = load_frozen(root)
    require_source(manifest)
    attempted = [row for row in attempt_results(root, manifest) if row["status"] != "unstarted"]
    if any(
        row["status"] != "synthesized"
        or row.get("charged_credits") is None
        or row["charged_credits"] > row["reserved_credits"]
        for row in attempted
    ):
        raise ValueError("Previous failed/uncertain attempt prevents further paid dispatch")
    reserved = sum(row["reserved_credits"] for row in attempted)
    with client() as http:
        before_path = root / "quota-before.json"
        if not before_path.exists():
            write_json(before_path, subscription(http))
        before = json.loads(before_path.read_text())
        quota = subscription(http)
        require_quota(
            quota,
            sum(
                row["reserved_credits"] for row in manifest["attempts"] if not (root / "attempts" / row["id"]).exists()
            ),
        )
        checked_at = time.monotonic()
        for attempt in manifest["attempts"]:
            directory = root / "attempts" / attempt["id"]
            if directory.exists():
                continue
            require_source(manifest)
            if time.monotonic() - checked_at >= QUOTA_REFRESH_SECONDS:
                quota = subscription(http)
                checked_at = time.monotonic()
            require_quota(quota, attempt["reserved_credits"])
            if (
                quota["next_character_count_reset_unix"] != before["next_character_count_reset_unix"]
                or time.time() >= quota["next_character_count_reset_unix"]
            ):
                raise ValueError("Quota period changed")
            used = max(reserved, quota["character_count"] - before["character_count"])
            if used + attempt["reserved_credits"] > manifest.get("budget", {"max_credits": MAX_CREDITS})["max_credits"]:
                raise ValueError("Conservative credit ceiling reached")
            directory.mkdir(parents=True)
            write_json(
                directory / "started.json",
                {"at": utc_now(), "reservation": attempt["reserved_credits"], "quota": quota},
            )
            reserved += attempt["reserved_credits"]
            result = {"status": "uncertain", "started_at": utc_now()}
            abort = False
            try:
                response = http.post(
                    f"{API_URL}/text-to-speech/{attempt['voice_id']}",
                    params={"output_format": manifest["output_format"]},
                    json=attempt["request"],
                )
                result.update(
                    {
                        "http_status": response.status_code,
                        "headers": {key: response.headers.get(key) for key in CHARGE_HEADERS},
                    }
                )
                (directory / "response.bin").write_bytes(response.content)
                result["response_sha256"] = digest(response.content)
                charge = response.headers.get("character-cost")
                parsed = float(charge) if charge is not None else None
                result["charged_credits"] = (
                    parsed if parsed is not None and math.isfinite(parsed) and parsed >= 0 else None
                )
                response.raise_for_status()
                if (
                    not response.content
                    or len(response.content) % 2
                    or response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    not in PCM_CONTENT_TYPES
                ):
                    raise ValueError("Invalid PCM response")
                source = response.content
                if manifest["output_format"] == "pcm_24000":
                    source = resample_pcm16(source, 24000, corpus.SAMPLE_RATE)
                elif manifest["output_format"] != "pcm_16000":
                    raise ValueError("Unsupported frozen PCM format")
                (directory / "source.pcm").write_bytes(source)
                result["status"] = "synthesized"
                result["pcm_sha256"] = digest(source)
                charge = result["charged_credits"]
                abort = charge is None or charge > attempt["reserved_credits"]
            except Exception as exc:
                result["status"] = "failed"
                result["error_type"] = type(exc).__name__
                abort = True
            finally:
                result["finished_at"] = utc_now()
                write_json(directory / "result.json", result)
            print(
                f"{attempt['id']}: {result['status']}, charge={result.get('charged_credits', 'unknown')}, reserved={reserved}",
                flush=True,
            )
            if abort:
                raise ValueError(
                    "Stopped on synthesis failure or unavailable/out-of-reservation charge; no replacement retry"
                )


def settle(root: Path) -> None:
    manifest = load_frozen(root)
    before = json.loads((root / "quota-before.json").read_text())
    rows = attempt_results(root, manifest)
    charges = [row.get("charged_credits") for row in rows if row["status"] != "unstarted" and "cache_origin" not in row]
    known = sum(charge for charge in charges if charge is not None)
    history = root / "quota-settlement.jsonl"
    samples = []
    with client() as http:
        for index in range(SETTLEMENT_SAMPLES):
            if index:
                time.sleep(SETTLEMENT_WAIT_SECONDS)
            sample = subscription(http)
            sample["delta"] = sample["character_count"] - before["character_count"]
            samples.append(sample)
            with history.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            settled = (
                index >= 1
                and sample["delta"] == samples[-2]["delta"] == known
                and all(charge is not None for charge in charges)
                and sample["next_character_count_reset_unix"] == before["next_character_count_reset_unix"]
            )
            print(f"Quota delta={sample['delta']}; response charges={known}; reconciled={settled}", flush=True)
            if settled:
                break
    write_json(
        root / f"settlement-{time.time_ns()}.json",
        {
            "at": utc_now(),
            "response_charge_subtotal": known,
            "unknown_charge_attempts": charges.count(None),
            "quota_delta": samples[-1]["delta"],
            "reconciled": settled,
            "attempt_status_counts": {
                status: sum(row["status"] == status for row in rows)
                for status in ("synthesized", "failed", "uncertain", "unstarted")
            },
            "attribution": "Account delta; concurrent use is not independently excluded",
        },
    )
