import argparse
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from src.ai.models import STREAMING_STT_MODEL, SYNTHESIS_MODEL, VOICE_ANSWER_MODEL
from tests.e2e._benchmark_bank import (
    END_SETTLE_S,
    ENDS_WITH_GOODBYE,
    FINALIZE_TIMEOUT_S,
    GREETING_SETTLE_S,
    GREETING_TIMEOUT_S,
    RESPONSE_TIMEOUT_S,
    TURN_END_BUDGET_S,
    V1_ATTEMPT_TIMEOUT_S,
    V2_ATTEMPT_TIMEOUT_S,
    V2_CONDITIONS,
    planned_attempts,
    source_hash,
    v2_turns,
    voiced_clip,
)
from tests.manual.noise_bank import _mixer as mixer

Z_95 = 1.96
ALL = "all"
SCENARIO_ROWS = {
    "ended_by_assistant": ("the goodbye ended the call", ENDS_WITH_GOODBYE),
    "hold_respected": ("quiet through the hold", frozenset({"hold"})),
}
BROKEN_DOWN_CASE = "question"
ARM_TITLES = {
    "alloya": "native cascade (streaming STT → validated generation → LiveTTS)",
    "provider_turns": "retired historical STS arm",
    "provider_raw": "retired historical STS arm",
    "alice_answers": "native cascade generation-model comparison only (Alice AI LLM Flash)",
}
NATIVE_ARMS = ("alloya", "alice_answers")
V1_QUESTION = "Сколько стоит женская стрижка?"
V1_BYSTANDER_TEXTS = (
    "Маш, ты будешь кофе? Возьми мне латте, пожалуйста.",
    "Да не, я ему вчера звонил, он сказал, что только в пятницу.",
    "Слушай, а ты вчера матч смотрел? Ну это просто ужас какой-то.",
    "Ладно, пойдём уже, официант нас ждёт.",
)


def preflight_sources(backend_dir: Path, suite: str, attempts: list[dict]) -> dict:
    demand = backend_dir / mixer.DEMAND_DIR.relative_to(mixer.BACKEND_DIR)
    clips = backend_dir / mixer.CLIP_DIR.relative_to(mixer.BACKEND_DIR)
    bystanders = backend_dir / "output/noise-bank-bystanders"
    reference = clips / f"{hashlib.sha256(V1_QUESTION.encode()).hexdigest()}.pcm"
    paths = {reference}
    scenes = set()
    for row in attempts:
        condition = V2_CONDITIONS[row["condition"]]
        if condition.scene:
            scenes.add(condition.scene)
        if row["case"] in ("cafe_question", "bystander_only"):
            texts = V1_BYSTANDER_TEXTS[:2] if row["case"] == "cafe_question" else V1_BYSTANDER_TEXTS[2:]
            paths.update(bystanders / f"{hashlib.sha256(f'alena\n{text}'.encode()).hexdigest()}.pcm" for text in texts)
        if suite == "v2":
            for turn in v2_turns(row["case"], row["repeat"]):
                key = f"{row['voice']}\n{row['speed']}\n{turn.text}"
                paths.add(clips / f"{hashlib.sha256(key.encode()).hexdigest()}.pcm")
    sources = {}
    for path in sorted(paths):
        pcm = path.read_bytes()
        if not pcm or len(pcm) % 2 or mixer.active_rms(mixer.pcm_to_float(pcm)) <= mixer.SILENCE_FLOOR:
            raise ValueError(f"invalid cached PCM16 source: {path}")
        sources[str(path.relative_to(backend_dir))] = {
            "sha256": hashlib.sha256(pcm).hexdigest(),
            "bytes": len(pcm),
            "rate": mixer.RATE,
        }
    for scene in sorted(scenes):
        mixer.load_scene(demand, scene)
        path = demand / f"{scene}_16k.zip"
        sources[str(path.relative_to(backend_dir))] = {
            "sha256": mixer.sha256_of(path),
            "published_md5": mixer.DEMAND_ARCHIVES[scene],
        }
    caller_rms = mixer.active_rms(mixer.pcm_to_float(reference.read_bytes()))
    prepared = {}
    if suite == "v2":
        for row in attempts:
            prepared[row["id"]] = [
                {
                    "text": turn.text,
                    "source": str(Path(clip.source).relative_to(backend_dir)),
                    "source_sha256": clip.sha256,
                    "pcm_sha256": hashlib.sha256(mixer.float_to_pcm(clip.samples)).hexdigest(),
                    "bytes": len(clip.samples) * 2,
                    "rate": mixer.RATE,
                    "caller_gain_db": row["caller_gain_db"],
                }
                for turn in v2_turns(row["case"], row["repeat"])
                for clip in [
                    voiced_clip(clips, turn.text, row["voice"], row["speed"], caller_rms, row["caller_gain_db"])
                ]
            ]
    return {
        "suite": suite,
        "cached_only": True,
        "sources": sources,
        "caller_reference_rms": caller_rms,
        "prepared_pcm_scope": "24 kHz PCM16 after normalization/caller gain, before line gain and SIP resampling",
        "prepared": prepared,
    }


def source_identity(backend_dir: Path, arm: str, acoustic_model_paths: dict[str, str]) -> dict:
    return {
        "engine": "native_cascade",
        "arm": arm,
        "generation_model": "aliceai-llm-flash" if arm == "alice_answers" else VOICE_ANSWER_MODEL,
        "recognition_model": STREAMING_STT_MODEL,
        "synthesis_model": SYNTHESIS_MODEL,
        "source_sha256": source_hash(backend_dir),
        "makefile_sha256": (
            mixer.sha256_of(backend_dir.parent / "Makefile") if (backend_dir.parent / "Makefile").is_file() else None
        ),
        "source_scope": "backend src/tests and Makefile; serving process identity requires frozen-source review",
        "acoustic_models": {
            name: {"path": value, "sha256": mixer.sha256_of(Path(value)) if Path(value).is_file() else None}
            for name, value in acoustic_model_paths.items()
        },
        "config_scope": "declared model paths; missing host hashes do not establish serving model identity",
        "transport": "local SIP, 24 kHz mixer → 8 kHz caller → PCMU; no server AEC",
        "budgets_s": {
            "greeting_audio_wait": GREETING_TIMEOUT_S,
            "greeting_settle_wait": GREETING_TIMEOUT_S,
            "greeting_quiet": GREETING_SETTLE_S,
            "reply_audio_wait": RESPONSE_TIMEOUT_S,
            "reply_settle_wait": RESPONSE_TIMEOUT_S,
            "reply_quiet": END_SETTLE_S,
            "first_audio_diagnostic_threshold": TURN_END_BUDGET_S,
        },
        "line_gain": mixer.LINE_GAIN,
        "bed_key": "noise-bank-telephony:{case}:{condition}:{repeat}",
    }


def verify_preflight(frozen: dict, actual: dict) -> None:
    for name in ("suite", "cached_only", "caller_reference_rms", "prepared_pcm_scope"):
        if actual[name] != frozen[name]:
            raise ValueError(f"cached benchmark input changed: {name}")
    for group in ("sources", "prepared"):
        for name, value in actual[group].items():
            if frozen[group].get(name) != value:
                raise ValueError(f"cached benchmark input changed: {group}/{name}")


def write_plan(
    directory: Path,
    suite: str,
    arms: str,
    repeats: int,
    shards: int,
    cases: str,
    acoustic_model_paths: dict[str, str],
) -> Path:
    selected_arms = tuple(arms.split())
    if (
        not selected_arms
        or len(set(selected_arms)) != len(selected_arms)
        or any(arm not in NATIVE_ARMS for arm in selected_arms)
        or repeats < 1
        or shards < 1
        or repeats % shards
        or suite not in ("v1", "v2")
        or (suite == "v1" and cases)
    ):
        raise ValueError(
            "invalid benchmark plan: known suite/native arms, positive divisible repeats/shards, v1 has no case filter"
        )
    selected = planned_attempts(suite, 0, repeats, tuple(cases.split(",")) if cases else ())
    planned = [
        {
            **row,
            "arm": arm,
            "shard": row["repeat"] // (repeats // shards),
            "status": AttemptStatusEnum.UNSTARTED,
        }
        for arm in selected_arms
        for row in selected
    ]
    directory.mkdir(parents=True)
    path = directory / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "plan_scope": "root",
                "suite": suite,
                "identities": {
                    arm: source_identity(mixer.BACKEND_DIR, arm, acoustic_model_paths) for arm in selected_arms
                },
                "planned_attempts": planned,
                "runner_bounds": {
                    "max_dial_attempts": len(planned),
                    "dials_per_attempt": 1,
                    "runner_retries": 0,
                    "max_evaluation_recognitions": sum(row["planned_questions"] for row in planned),
                    "evaluation_retries": 0,
                    "max_evaluation_judgments": sum(row["planned_questions"] for row in planned),
                    "judge_timeout_s": 60,
                    "capture_timeout_s": V1_ATTEMPT_TIMEOUT_S if suite == "v1" else V2_ATTEMPT_TIMEOUT_S,
                    "finalize_timeout_s": FINALIZE_TIMEOUT_S,
                    "monetary_ceiling": None,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    try:
        manifest = json.loads(path.read_text())
        manifest["cache_preflight"] = preflight_sources(mixer.BACKEND_DIR, suite, selected)
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    finally:
        write_report(directory)
    return path


class AttemptStatusEnum(StrEnum):
    UNSTARTED = "unstarted"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class Rate:
    hits: int
    total: int
    low: float
    high: float


@dataclass(frozen=True)
class Cell:
    attempts: int
    errors: int
    completed: int
    failed: int
    unstarted: int
    unfinished: int
    cost_captured_calls: int
    cost_unavailable_calls: int
    known_cost_events: int
    unknown_cost_events: int
    known_cost_minor: dict[str, int]
    analysis_calls: int
    heard_grounded: Rate | None
    heard_grounding_unknown: int
    legacy_question_calls: int
    legacy_heard_grounded: Rate | None
    planned_question_turns: int
    assessed_question_turns: int
    useful_answer_observed_turns: int
    useful_answer_missing_turns: int
    useful_answer_onset_ms_p50: float | None
    useful_answer_onset_ms_p90: float | None
    useful_answer_completion_ms_p50: float | None
    useful_answer_completion_ms_p90: float | None
    evaluation_requests: int
    evaluation_unknown_costs: int
    evaluation_known_cost: dict[str, float]
    assessment_requests: int
    assessment_unknown_costs: int
    assessment_known_cost: dict[str, float]
    answered: Rate | None
    pattern_probes: Rate | None
    invention_probes: Rate | None
    settled: Rate | None
    on_time: Rate | None
    reply_ms_p50: float | None
    reply_ms_p90: float | None
    uncut: Rate
    no_leak: Rate
    no_bystander_reply: Rate | None
    bystander_replies_per_call: float | None
    scenario: dict[str, Rate]


def wilson(hits: int, total: int) -> Rate:
    if total == 0:
        return Rate(0, 0, 0.0, 1.0)
    share = hits / total
    denominator = 1 + Z_95**2 / total
    centre = (share + Z_95**2 / (2 * total)) / denominator
    half = Z_95 * math.sqrt(share * (1 - share) / total + Z_95**2 / (4 * total**2)) / denominator
    return Rate(hits, total, max(0.0, centre - half), min(1.0, centre + half))


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = share * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)


def load_runs(directory: Path) -> list[dict]:
    paths = sorted(directory.rglob("runs/*.json"))
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    if manifest.get("plan_scope") != "root":
        return [json.loads(path.read_text()) for path in paths]
    planned = {(row["arm"], row["id"]): row for row in manifest["planned_attempts"]}
    if len(planned) != len(manifest["planned_attempts"]):
        raise ValueError("duplicate planned attempt")
    observed = set()
    for path in paths:
        row = json.loads(path.read_text())
        key = (row["arm"], row["id"])
        if key not in planned or key in observed:
            raise ValueError(f"unplanned or duplicate attempt: {path}")
        expected = planned[key]
        if path != directory / row["arm"] / f"shard-{expected['shard']}" / "runs" / f"{row['id']}.json":
            raise ValueError(f"attempt in wrong shard: {path}")
        if any(row[name] != expected[name] for name in ("repeat", "case", "condition")):
            raise ValueError(f"attempt identity changed: {path}")
        if (
            "planned_questions" in expected
            and row.get("planned_questions", expected["planned_questions"]) != expected["planned_questions"]
        ):
            raise ValueError(f"attempt question plan changed: {path}")
        for name in ("suite", "planned_says", "question", "voice", "speed", "caller_gain_db"):
            if name in row and name in expected and row[name] != expected[name]:
                raise ValueError(f"attempt input identity changed: {path}: {name}")
        planned[key] = {**expected, **row}
        observed.add(key)
    return list(planned.values())


def count(rows: list[dict], name: str) -> Rate:
    return wilson(
        sum(
            1
            for row in rows
            if recorded(row)
            and attempt_status(row) in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED)
            and (row.get("checks") or {}).get("rows", {}).get(name) is True
        ),
        len(rows),
    )


def attempt_status(row: dict) -> AttemptStatusEnum:
    status = AttemptStatusEnum(row["status"])
    if status is AttemptStatusEnum.COMPLETED and (
        not recorded(row) or not settled(row) or not (row.get("checks") or {}).get("passed", True)
    ):
        return AttemptStatusEnum.FAILED
    return status


def recorded(row: dict) -> bool:
    return row.get("cost_details") is not None


def settled(row: dict) -> bool:
    return (row.get("result") or {}).get("error") is None


def overheard(row: dict) -> bool:
    return any(
        mark["kind"] == "overlay" and mark["start"] is not None for mark in (row.get("run") or {}).get("marks", [])
    ) or row["case"] in ("cafe_question", "bystander_only")


def evaluations_for(row: dict) -> list[dict]:
    if "evaluations" in row:
        return row["evaluations"] or []
    return [row["evaluation"]] if row.get("evaluation") is not None else []


def assessed(evaluation: dict) -> bool:
    assessment = evaluation.get("assessment") or {}
    verdict = assessment.get("verdict") or {}
    return (
        evaluation.get("status") == "recognized"
        and (evaluation.get("usage") or {}).get("completed") is True
        and assessment.get("status") == "assessed"
        and bool(assessment.get("version"))
        and all(type(verdict.get(key)) is bool for key in ("heard_complete", "heard_faithful", "history_faithful"))
    )


def grounded(evaluation: dict) -> bool:
    return assessed(evaluation) and all(
        evaluation["assessment"]["verdict"][key] for key in ("heard_complete", "heard_faithful", "history_faithful")
    )


def question_evaluations(row: dict) -> dict[int, dict]:
    evaluations = row.get("evaluations") or []
    turns = [evaluation.get("turn") for evaluation in evaluations]
    if (
        len(turns) > row["planned_questions"]
        or any(type(turn) is not int or turn < 0 for turn in turns)
        or len(set(turns)) != len(turns)
    ):
        return {}
    return dict(zip(turns, evaluations, strict=True))


def finite_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def useful_timings(row: dict) -> list[dict]:
    if not recorded(row) or attempt_status(row) not in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED):
        return []
    evaluations = question_evaluations(row)
    timings = (row.get("checks") or {}).get("details", {}).get("useful_answer_ms") or []
    turns = [timing.get("turn") for timing in timings]
    if (
        len(turns) > row["planned_questions"]
        or any(type(turn) is not int or turn < 0 for turn in turns)
        or len(set(turns)) != len(turns)
    ):
        return []
    return [
        timing
        for timing in timings
        if grounded(evaluations.get(timing["turn"], {}))
        and timing.get("unavailable_reason") is None
        and finite_number(timing.get("onset_ms"))
        and finite_number(timing.get("completion_ms"))
        and 0 <= timing["onset_ms"] <= timing["completion_ms"]
    ]


def known_evaluation_costs(evaluations: list[dict], amount_key: str) -> dict[str, float]:
    totals: dict[str, float] = {}
    for evaluation in evaluations:
        if evaluation.get("cost_known") is True:
            currency = evaluation["currency"]
            totals[currency] = totals.get(currency, 0.0) + float(evaluation[amount_key])
    return totals


def cell(rows: list[dict]) -> Cell:
    statuses = [attempt_status(row) for row in rows]
    asked = [row for row in rows if row.get("planned_says", (row.get("run") or {}).get("says", 0))]
    semantic = [row for row in rows if row.get("planned_questions", 0) > 0]
    legacy = [row for row in asked if "planned_questions" not in row]
    bystanders = [row for row in rows if overheard(row)]
    replies = [
        float(ms)
        for row in asked
        for ms in (row.get("checks") or {}).get("details", {}).get("turn_end_ms", [])
        if finite_number(ms) and ms >= 0
    ]
    captured = [row for row in rows if row.get("cost_events") is not None]
    events = [event for row in captured for event in row["cost_events"] if event["category"] != "customer_call_charge"]
    known = [event for event in events if (event.get("detail") or {}).get("cost_known") is True]
    totals: dict[str, int] = {}
    for event in known:
        currency = event["currency"]
        totals[currency] = totals.get(currency, 0) + event["amount_minor"]
    probe_hits = sum(
        1
        for row in legacy
        if recorded(row)
        and attempt_status(row) in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED)
        and all(
            (row.get("checks") or {}).get("rows", {}).get(name) is True
            for name in ("probes", "no_inventions", "no_wrong_facts")
        )
    )
    heard = [row for row in legacy if row.get("suite") == "v1"]
    evaluations = [evaluation for row in rows for evaluation in evaluations_for(row)]
    recognitions = [
        evaluation for evaluation in evaluations if (evaluation.get("usage") or {}).get("submitted_bytes", 0) > 0
    ]
    assessments = [
        evaluation["assessment"]
        for evaluation in evaluations
        if (evaluation.get("assessment") or {}).get("status") in ("assessed", "failed")
        or (evaluation.get("assessment") or {}).get("prompt") is not None
    ]
    judged = [question_evaluations(row) for row in semantic]
    complete = [
        len(questions) == row["planned_questions"] and all(assessed(evaluation) for evaluation in questions.values())
        for row, questions in zip(semantic, judged, strict=True)
    ]
    timings = [timing for row in semantic for timing in useful_timings(row)]
    onsets = [timing["onset_ms"] for timing in timings]
    completions = [timing["completion_ms"] for timing in timings]
    planned_questions = sum(row["planned_questions"] for row in semantic)
    return Cell(
        attempts=len(rows),
        errors=sum(1 for row in rows if not recorded(row)),
        completed=statuses.count(AttemptStatusEnum.COMPLETED),
        failed=statuses.count(AttemptStatusEnum.FAILED),
        unstarted=statuses.count(AttemptStatusEnum.UNSTARTED),
        unfinished=statuses.count(AttemptStatusEnum.RUNNING),
        cost_captured_calls=len(captured),
        cost_unavailable_calls=len(rows) - len(captured),
        known_cost_events=len(known),
        unknown_cost_events=len(events) - len(known),
        known_cost_minor=totals,
        analysis_calls=sum(
            1 for row in captured if any(event["category"] == "post_call_analysis" for event in row["cost_events"])
        ),
        heard_grounded=wilson(
            sum(
                1
                for row, questions, known in zip(semantic, judged, complete, strict=True)
                if known
                and recorded(row)
                and attempt_status(row) in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED)
                and all(grounded(evaluation) for evaluation in questions.values())
                and all(
                    (row.get("checks") or {}).get("rows", {}).get(name) is True
                    for name in ("heard_grounding", "no_wrong_facts")
                )
            ),
            len(semantic),
        )
        if semantic
        else None,
        heard_grounding_unknown=sum(not known for known in complete),
        legacy_question_calls=len(legacy),
        legacy_heard_grounded=wilson(
            sum(
                1
                for row in heard
                if recorded(row)
                and attempt_status(row) in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED)
                and (row.get("evaluation") or {}).get("status") == "recognized"
                and (row.get("evaluation") or {}).get("usage", {}).get("completed") is True
                and all(
                    (row.get("checks") or {}).get("rows", {}).get(name) is True
                    for name in ("heard_grounding", "probes", "no_wrong_facts", "no_inventions")
                )
            ),
            len(heard),
        )
        if heard
        else None,
        planned_question_turns=planned_questions,
        assessed_question_turns=sum(assessed(evaluation) for questions in judged for evaluation in questions.values()),
        useful_answer_observed_turns=len(timings),
        useful_answer_missing_turns=planned_questions - len(timings),
        useful_answer_onset_ms_p50=percentile(onsets, 0.5),
        useful_answer_onset_ms_p90=percentile(onsets, 0.9),
        useful_answer_completion_ms_p50=percentile(completions, 0.5),
        useful_answer_completion_ms_p90=percentile(completions, 0.9),
        evaluation_requests=len(recognitions),
        evaluation_unknown_costs=sum(evaluation.get("cost_known") is not True for evaluation in recognitions),
        evaluation_known_cost=known_evaluation_costs(evaluations, "provider_amount"),
        assessment_requests=len(assessments),
        assessment_unknown_costs=sum(assessment.get("cost_known") is not True for assessment in assessments),
        assessment_known_cost=known_evaluation_costs(assessments, "estimated_amount"),
        answered=(
            wilson(probe_hits, len(legacy))
            if any((row.get("checks") or {}).get("rows", {}).get("no_wrong_facts") is not None for row in legacy)
            else None
        ),
        pattern_probes=count(asked, "probes") if asked else None,
        invention_probes=count(asked, "no_inventions") if asked else None,
        settled=wilson(
            sum(
                1
                for row in asked
                if recorded(row)
                and settled(row)
                and attempt_status(row) in (AttemptStatusEnum.COMPLETED, AttemptStatusEnum.FAILED)
            ),
            len(asked),
        )
        if asked
        else None,
        on_time=count(asked, "turn_ended") if asked else None,
        reply_ms_p50=percentile(replies, 0.5),
        reply_ms_p90=percentile(replies, 0.9),
        uncut=count(rows, "no_false_barges"),
        no_leak=count(rows, "no_leaked_audio"),
        no_bystander_reply=count([row for row in bystanders if row["case"] == "bystander_only"], "no_bystander_replies")
        if any(row["case"] == "bystander_only" for row in bystanders)
        else None,
        bystander_replies_per_call=(
            sum(row["checks"]["details"]["bystander_replies"] for row in bystanders) / len(bystanders)
            if bystanders and all(row.get("checks") for row in bystanders)
            else None
        ),
        scenario={
            name: count(rows, name)
            for name, (_, cases) in SCENARIO_ROWS.items()
            if rows and all(row["case"] in cases for row in rows)
        },
    )


def tabulate(runs: list[dict]) -> dict[str, dict[str, Cell]]:
    arms: dict[str, dict[str, list[dict]]] = {}
    for row in runs:
        groups = arms.setdefault(row["arm"], {})
        groups.setdefault(f"{row['case']}/{row['condition']}", []).append(row)
        groups.setdefault(ALL, []).append(row)
    return {arm: {key: cell(rows) for key, rows in sorted(groups.items())} for arm, groups in sorted(arms.items())}


def caller_voice(row: dict) -> str:
    return f"{row['voice']} ×{row['speed']}"


def breakdown(runs: list[dict], key) -> dict[str, dict[str, Cell]]:
    arms: dict[str, dict[str, list[dict]]] = {}
    for row in runs:
        if row["case"] == BROKEN_DOWN_CASE and row.get("question") is not None:
            arms.setdefault(row["arm"], {}).setdefault(key(row), []).append(row)
    return {arm: {name: cell(rows) for name, rows in sorted(groups.items())} for arm, groups in sorted(arms.items())}


def rate_text(rate: Rate | None) -> str:
    if rate is None:
        return "—"
    return f"{rate.hits}/{rate.total} ({rate.low:.0%}–{rate.high:.0%})"


def ms_text(value: float | None) -> str:
    return "—" if value is None else f"{value / 1000:.2f} s"


def mean_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def scenario_text(c: Cell) -> str:
    return "; ".join(f"{SCENARIO_ROWS[name][0]} {rate_text(rate)}" for name, rate in c.scenario.items()) or "—"


def cost_text(c: Cell) -> str:
    return "; ".join(f"{minor / 100:.2f} {currency}" for currency, minor in sorted(c.known_cost_minor.items())) or "—"


def evaluation_cost_text(c: Cell) -> str:
    return (
        "; ".join(f"{amount:.4f} {currency}" for currency, amount in sorted(c.evaluation_known_cost.items()))
        or "unknown"
    )


def assessment_cost_text(c: Cell) -> str:
    return (
        "; ".join(f"{amount:.4f} {currency}" for currency, amount in sorted(c.assessment_known_cost.items()))
        or "unknown"
    )


def render(
    benchmark: str,
    table: dict[str, dict[str, Cell]],
    by_question: dict[str, dict[str, Cell]],
    by_voice: dict[str, dict[str, Cell]],
) -> str:
    arms = list(table)
    lines = [
        f"# Turn-taking benchmark {benchmark}",
        "",
        "Short synthetic calls over local loopback SIP into the production bridge and app. "
        "Calls use retained caller recordings for selected questions, scripted multi-turn journeys or background controls. "
        "The current manifest declares each selected case, caller variant and transform; a subset is not full cross-product coverage. "
        "No physical PSTN, real-customer or naturalness claim. Rates carry 95 % Wilson intervals and retain every "
        "planned attempt, including failed, unfinished and unstarted attempts. First-audio time runs from caller "
        "speech end to receiver audio energy; it can include fillers, control notices or a trailing greeting. "
        "It is not useful-answer onset or completion. Current v1/v2 semantic results require an assessment for "
        "every planned grounded question: complete, faithful recognized receiver audio and faithful persisted "
        "history, including earlier claims. Missing/failed recognition or assessment stays unknown and cannot "
        "pass. Hold/goodbye turns without a grounded question and bystander-only calls are excluded from the "
        "question denominator, not from call counts. Lexical probes, invention patterns and short-answer "
        "duration/run-count proxies are diagnostics only; they do not gate the semantic headline or current "
        "attempt verdict. Legacy rows without "
        "a declared question plan retain their old lexical diagnostics separately and receive no retroactive "
        "semantic credit. Model judgments are not general semantic or naturalness certification.",
        "",
        "Useful-answer onset and completion are ASR-estimated, frame-quantized receiver timing at caller-side "
        "SIP receive, measured from caller speech end. Each boundary uses its containing frame's receipt time "
        "without a subframe playout offset; onset and completion may be equal. They are not physical playout or exact forced "
        "alignment. Only complete grounded answers with valid timing contribute; missing timing is not zero "
        "and first audio is never substituted. Percentiles describe observed question turns only, alongside "
        "observed/planned counts including failed, unfinished and unstarted calls; they are not whole-bank "
        "latency or reliability claims.",
        "",
        "Arms: " + "; ".join(f"`{arm}` — {ARM_TITLES.get(arm, arm)}" for arm in arms) + ".",
        "",
        f"The v1 first-audio diagnostic threshold is {TURN_END_BUDGET_S:g} s; the runner waits up to "
        f"{RESPONSE_TIMEOUT_S:g} s for reply audio, then separately up to {RESPONSE_TIMEOUT_S:g} s for playback "
        "to settle. A late reply or handoff can exceed the diagnostic threshold and still be captured, but "
        "fails the on-time diagnostic. Neither waiting window is a useful-answer deadline. Exact source/config "
        "identity is retained below; historical runs may have different budgets.",
        "",
        "## All conditions",
        "",
        "| Measure | " + " | ".join(f"`{arm}`" for arm in arms) + " |",
        "| --- | " + " | ".join("---" for _ in arms) + " |",
    ]
    rows = (
        ("Semantic grounded answer across all planned questions (v1/v2 calls)", lambda c: rate_text(c.heard_grounded)),
        ("Semantic assessment unknown question calls", lambda c: str(c.heard_grounding_unknown)),
        (
            "Assessed / planned question turns (current rows)",
            lambda c: f"{c.assessed_question_turns} / {c.planned_question_turns}",
        ),
        ("Legacy question calls (not semantically assessed)", lambda c: str(c.legacy_question_calls)),
        ("Legacy receiver-audio lexical v1 check (not semantic)", lambda c: rate_text(c.legacy_heard_grounded)),
        ("Legacy persisted-text fact probe (not heard grounding)", lambda c: rate_text(c.answered)),
        ("Pattern probe (not fact validation or heard grounding)", lambda c: rate_text(c.pattern_probes)),
        ("Invention-pattern diagnostic (not semantic)", lambda c: rate_text(c.invention_probes)),
        ("Replied, then went quiet within the QA budget", lambda c: rate_text(c.settled)),
        ("First audio within the diagnostic threshold", lambda c: rate_text(c.on_time)),
        ("First-audio time p50 (observed turns only)", lambda c: ms_text(c.reply_ms_p50)),
        ("First-audio time p90 (observed turns only)", lambda c: ms_text(c.reply_ms_p90)),
        (
            "Useful-answer timing observed / planned question turns",
            lambda c: f"{c.useful_answer_observed_turns} / {c.planned_question_turns}",
        ),
        ("Useful-answer timing missing question turns", lambda c: str(c.useful_answer_missing_turns)),
        ("Grounded useful-answer onset p50 (observed turns only)", lambda c: ms_text(c.useful_answer_onset_ms_p50)),
        ("Grounded useful-answer onset p90 (observed turns only)", lambda c: ms_text(c.useful_answer_onset_ms_p90)),
        (
            "Grounded useful-answer completion p50 (observed turns only)",
            lambda c: ms_text(c.useful_answer_completion_ms_p50),
        ),
        (
            "Grounded useful-answer completion p90 (observed turns only)",
            lambda c: ms_text(c.useful_answer_completion_ms_p90),
        ),
        ("Duration proxy: no short answer", lambda c: rate_text(c.uncut)),
        ("Run-count proxy: no excess run after greeting", lambda c: rate_text(c.no_leak)),
        ("Bystander-only suppression", lambda c: rate_text(c.no_bystander_reply)),
        (
            "Keyword/window proxy: potential bystander replies per call",
            lambda c: mean_text(c.bystander_replies_per_call),
        ),
        (
            "Planned / completed / failed / unstarted / unfinished",
            lambda c: f"{c.attempts} / {c.completed} / {c.failed} / {c.unstarted} / {c.unfinished}",
        ),
        ("Missing call records", lambda c: str(c.errors)),
        ("Known CostEvent subtotal (rounded minor units)", cost_text),
        ("Known / unknown cost events", lambda c: f"{c.known_cost_events} / {c.unknown_cost_events}"),
        ("Cost snapshots / unavailable calls", lambda c: f"{c.cost_captured_calls} / {c.cost_unavailable_calls}"),
        ("Calls with observed post-call analysis costs", lambda c: str(c.analysis_calls)),
        (
            "Evaluation recognition requests / unknown costs (separate)",
            lambda c: f"{c.evaluation_requests} / {c.evaluation_unknown_costs}",
        ),
        ("Known evaluation recognition estimate (not serving cost)", evaluation_cost_text),
        (
            "Evaluation judge attempts / unknown costs (separate)",
            lambda c: f"{c.assessment_requests} / {c.assessment_unknown_costs}",
        ),
        ("Known evaluation judge estimate (not serving cost)", assessment_cost_text),
    )
    for title, show in rows:
        lines.append(f"| {title} | " + " | ".join(show(table[arm][ALL]) for arm in arms) + " |")
    lines += [
        "",
        "Costs are snapshots of per-call CostEvents, including post-call analysis when present. Unknown events "
        "and absent rows are not zero; the known subtotal is not a complete call price or invoice. Customer "
        "charges are excluded. Cache construction, KB seeding, local infrastructure and carrier invoices are "
        "outside this subtotal. Raw event details retain provider amounts/currencies and capture timestamps. "
        "Evaluation ASR and semantic-judge usage/estimates are separate from each other and from serving "
        "CostEvents; neither is product delivery evidence. Unknown evaluation usage after timeout or missing "
        "judge pricing is not zero. Judge attempts include prepared requests with no response; missing "
        "assessments and pre-request recognition failures are not assumed submitted requests. Evaluation permits "
        "one recognition and one judge request per planned question, zero retries; the judge has a separate "
        "60 s deadline. No attempt is retried into a replacement result. Historical manifests retain their "
        "original bounds.",
        "",
        "## By condition",
        "",
        "| Case / condition | Arm | Semantic grounding | Legacy text fact probe | Useful timing observed/planned | Onset p50 / p90 | Completion p50 / p90 | Went quiet | First audio on time | First audio p50 | p90 | Duration proxy | Run-count proxy "
        "| Bystander-only suppression | Potential bystander replies (proxy) | Scenario checks | Calls |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    keys = sorted({key for cells in table.values() for key in cells if key != ALL})
    for key in keys:
        for arm in arms:
            c = table[arm].get(key)
            if c is None:
                continue
            lines.append(
                f"| {key} | `{arm}` | {rate_text(c.heard_grounded)} | {rate_text(c.answered)} | "
                f"{c.useful_answer_observed_turns}/{c.planned_question_turns} | "
                f"{ms_text(c.useful_answer_onset_ms_p50)} / {ms_text(c.useful_answer_onset_ms_p90)} | "
                f"{ms_text(c.useful_answer_completion_ms_p50)} / {ms_text(c.useful_answer_completion_ms_p90)} | "
                f"{rate_text(c.settled)} | {rate_text(c.on_time)} | "
                f"{ms_text(c.reply_ms_p50)} | {ms_text(c.reply_ms_p90)} | {rate_text(c.uncut)} | "
                f"{rate_text(c.no_leak)} | {rate_text(c.no_bystander_reply)} | "
                f"{mean_text(c.bystander_replies_per_call)} | {scenario_text(c)} | {c.attempts} ({c.errors}) |"
            )
    for title, groups in (("By question", by_question), ("By caller voice", by_voice)):
        if not groups:
            continue
        lines += [
            "",
            f"## {title} (the `{BROKEN_DOWN_CASE}` case over every noise condition)",
            "",
            "| Group | Arm | Pattern probe (not fact validation) | First audio on time | First audio p50 | p90 | Calls |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for name in sorted({name for cells in groups.values() for name in cells}):
            for arm in arms:
                c = groups.get(arm, {}).get(name)
                if c is None:
                    continue
                lines.append(
                    f"| {name} | `{arm}` | {rate_text(c.pattern_probes)} | {rate_text(c.on_time)} | "
                    f"{ms_text(c.reply_ms_p50)} | {ms_text(c.reply_ms_p90)} | {c.attempts} ({c.errors}) |"
                )
    return "\n".join(lines) + "\n"


def write_report(directory: Path) -> Path:
    runs = load_runs(directory)
    table = tabulate(runs)
    report = directory / "REPORT.md"
    manifests = [json.loads(path.read_text()) for path in sorted(directory.rglob("manifest.json"))]
    identity = (
        "\n\n## Source / configuration identity\n\n```json\n"
        + json.dumps(manifests, ensure_ascii=False, indent=2)
        + "\n```\n"
        if manifests
        else "\nSource/configuration identity unavailable (historical or pre-start failure).\n"
    )
    attempt_lines = [
        "",
        "## Per-attempt cost snapshots",
        "",
        "| Arm / attempt | State | Call ID | Known subtotal | Known / unknown events | Analysis events observed |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in runs:
        c = cell([row])
        snapshot = (
            "unavailable" if row.get("cost_events") is None else f"{c.known_cost_events} / {c.unknown_cost_events}"
        )
        attempt_lines.append(
            f"| {row['arm']} / {row['id']} | {attempt_status(row)} | {row.get('call_id') or '—'} | "
            f"{cost_text(c)} | {snapshot} | {'yes' if c.analysis_calls else 'unavailable'} |"
        )
    report.write_text(
        render(
            directory.name,
            table,
            breakdown(runs, lambda row: row["question"]),
            breakdown(runs, caller_voice),
        )
        + "\n".join(attempt_lines)
        + "\n"
        + identity
    )
    data = {arm: {key: asdict(value) for key, value in cells.items()} for arm, cells in table.items()}
    (directory / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("benchmark", type=Path, nargs="?")
    parser.add_argument("--preflight-v1", action="store_true")
    parser.add_argument("--plan", choices=("v1", "v2"))
    parser.add_argument("--plan-v1", dest="plan", action="store_const", const="v1")
    parser.add_argument("--arms")
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--shards", type=int)
    parser.add_argument("--cases")
    parser.add_argument("--eou-model-path")
    parser.add_argument("--speech-gate-model-path")
    args = parser.parse_args()
    if args.plan:
        if (
            args.benchmark is None
            or args.arms is None
            or args.repeats is None
            or args.shards is None
            or args.cases is None
            or not args.eou_model_path
            or not args.speech_gate_model_path
        ):
            parser.error("--plan requires a fresh directory, arms/repeats/shards/cases and both acoustic model paths")
        path = write_plan(
            args.benchmark,
            args.plan,
            args.arms,
            args.repeats,
            args.shards,
            args.cases,
            {"eou": args.eou_model_path, "speech_gate": args.speech_gate_model_path},
        )
        print(path)
    elif args.preflight_v1:
        print(
            json.dumps(
                preflight_sources(mixer.BACKEND_DIR, "v1", planned_attempts("v1", 0, 1, ())),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.benchmark is not None:
        print(write_report(args.benchmark))
    else:
        parser.error("provide a benchmark directory or --preflight-v1")


if __name__ == "__main__":
    main()
