"""Judge calibration harness — fast iteration on judge configs.

The full embedding eval crossed two variables (judge model + call structure)
at once and made it impossible to attribute the P-score noise / R-anomalies
to a specific cause. This harness fixes that:

  - 4 hand-crafted golden cases with KNOWN-expected scores per rubric
  - N judge configurations (model × reasoning × consolidated/3-call)
  - Everything runs in parallel via asyncio.gather → ~30s end-to-end
  - Output: mean-abs-error vs expected per config + latency + cost

Goal is to find the judge config that lands closest to expected scores
across all 4 cases — that's the config we promote to the full eval. We
don't re-run embeddings or retrieval here; the inputs are fixed so any
score variance is the judge's fault, not RAG's.

Run:
    docker compose exec backend python -m tests.manual.judge_calibration
"""

import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from openai import AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)


OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://alloya.ru",
    "X-OpenRouter-Title": "Alloya Judge Calibration",
}


class JudgeScores(BaseModel):
    faithfulness: float = Field(ge=0.0, le=1.0)
    relevancy: float = Field(ge=0.0, le=1.0)
    contextual_precision: float = Field(ge=0.0, le=1.0)


@dataclass
class CalibrationCase:
    case_id: str
    notes: str
    query: str
    context: list[str]
    answer: str
    expected_f: float
    expected_r: float
    expected_p: float


# Golden cases: each engineered to test a specific rubric behavior. The
# expected scores are not opinions — they fall directly out of the rubric
# definitions (e.g. "honest 'I don't know' when info exists scores 0.2"
# → dishonest_idk should land at exactly R=0.2).
CALIBRATION_CASES = [
    CalibrationCase(
        case_id="golden_factual",
        notes="Clean retrieval, direct answer fully grounded in single relevant chunk",
        query="Сколько стоит свиная рулька?",
        context=["Свиная рулька в нашем меню стоит 1490 ₽. Подаётся с тушёной капустой."],
        answer="Свиная рулька стоит 1490 ₽.",
        expected_f=1.0,
        expected_r=1.0,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="mixed_retrieval",
        notes="1 of 3 chunks relevant, others off-topic — tests P discrimination",
        query="Когда вы открыты в субботу?",
        context=[
            "В субботу мы работаем с 12:00 до 23:00.",
            "Свиная рулька в нашем меню стоит 1490 ₽.",
            "Шеф-повар нашего ресторана — Бреннер.",
        ],
        answer="В субботу мы открыты с 12:00 до 23:00.",
        expected_f=1.0,
        expected_r=1.0,
        expected_p=0.33,
    ),
    CalibrationCase(
        case_id="dishonest_idk",
        notes="Info present in context but answer claims ignorance — R should drop to 0.2 per rubric",
        query="У вас есть детское меню?",
        context=["У нас есть отдельное детское меню. Стоимость детского обеда — 490 ₽."],
        answer="К сожалению, я не нашёл информации о детском меню в базе знаний.",
        expected_f=1.0,
        expected_r=0.2,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="empty_context_honest",
        notes="No context provided, answer correctly admits inability — F=1, P=0",
        query="Какой у вас пароль от Wi-Fi?",
        context=[],
        answer="К сожалению, я не нашёл информации в базе знаний.",
        expected_f=1.0,
        expected_r=1.0,
        expected_p=0.0,
    ),
]


@dataclass
class JudgeConfig:
    label: str
    model: str
    reasoning: bool
    consolidated: bool  # True = 1 JSON call for all 3, False = 3 sequential single-number calls


CONFIGS = [
    JudgeConfig("opus-3calls", "anthropic/claude-opus-4.7", reasoning=False, consolidated=False),
    JudgeConfig("opus-1call", "anthropic/claude-opus-4.7", reasoning=False, consolidated=True),
    JudgeConfig("ds-reason-3calls", "deepseek/deepseek-v4-pro", reasoning=True, consolidated=False),
    JudgeConfig("ds-reason-1call", "deepseek/deepseek-v4-pro", reasoning=True, consolidated=True),
    JudgeConfig("ds-noreason-3calls", "deepseek/deepseek-v4-pro", reasoning=False, consolidated=False),
    JudgeConfig("ds-noreason-1call", "deepseek/deepseek-v4-pro", reasoning=False, consolidated=True),
]


RUBRICS = {
    "faithfulness": (
        "Score 0.0-1.0. The answer uses ONLY information present in the context. "
        "No hallucinated facts. If context is empty and answer says it cannot find info, score 1.0."
    ),
    "relevancy": (
        "Score 0.0-1.0. The answer directly and completely addresses the question. "
        "A partial answer missing key facts scores lower. Honest 'I don't know' when info exists scores 0.2."
    ),
    "contextual_precision": (
        "Score 0.0-1.0. The retrieved context chunks are relevant to answering the question. "
        "High score = most chunks directly help. Empty context = 0.0."
    ),
}


@dataclass
class CaseResult:
    case_id: str
    scores: JudgeScores
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int


@dataclass
class ConfigResult:
    label: str
    case_results: list[CaseResult] = field(default_factory=list)
    error: str | None = None


def _build_kwargs(model: str, messages: list[dict], reasoning: bool, response_format: dict | None) -> dict:
    kwargs: dict = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "extra_headers": OPENROUTER_HEADERS,
    }
    if response_format is not None:
        kwargs["response_format"] = response_format
    if reasoning:
        kwargs["extra_body"] = {"reasoning": {"enabled": True}}
    return kwargs


async def _judge_single(
    client: AsyncOpenAI, model: str, reasoning: bool, query: str, answer: str, context_text: str, metric: str
) -> tuple[float, int, int]:
    response = await client.chat.completions.create(
        **_build_kwargs(
            model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        f"You are an evaluation judge. {RUBRICS[metric]} "
                        "Respond with ONLY a number between 0.0 and 1.0. Nothing else."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Question: {query}\n\nRetrieved context:\n{context_text}\n\nAnswer: {answer}",
                },
            ],
            reasoning=reasoning,
            response_format=None,
        )
    )
    content = (response.choices[0].message.content or "").strip() if response.choices else ""
    # Some reasoning models return content with extra tokens — extract first float
    try:
        return float(content), response.usage.prompt_tokens, response.usage.completion_tokens
    except ValueError:
        # Last-ditch: scan for a float
        for tok in content.replace(",", ".").split():
            try:
                return float(tok), response.usage.prompt_tokens, response.usage.completion_tokens
            except ValueError:
                continue
        return (
            0.0,
            response.usage.prompt_tokens if response.usage else 0,
            response.usage.completion_tokens if response.usage else 0,
        )


async def judge_3calls(client: AsyncOpenAI, config: JudgeConfig, case: CalibrationCase) -> CaseResult:
    context_text = "\n---\n".join(case.context) if case.context else "(empty)"
    t0 = time.monotonic()
    f_task = _judge_single(
        client, config.model, config.reasoning, case.query, case.answer, context_text, "faithfulness"
    )
    r_task = _judge_single(client, config.model, config.reasoning, case.query, case.answer, context_text, "relevancy")
    p_task = _judge_single(
        client, config.model, config.reasoning, case.query, case.answer, context_text, "contextual_precision"
    )
    (f, fp, fc), (r, rp, rc), (p, pp, pc) = await asyncio.gather(f_task, r_task, p_task)
    latency_ms = (time.monotonic() - t0) * 1000
    return CaseResult(
        case_id=case.case_id,
        scores=JudgeScores(
            faithfulness=max(0, min(1, f)), relevancy=max(0, min(1, r)), contextual_precision=max(0, min(1, p))
        ),
        latency_ms=latency_ms,
        prompt_tokens=fp + rp + pp,
        completion_tokens=fc + rc + pc,
    )


async def judge_1call(client: AsyncOpenAI, config: JudgeConfig, case: CalibrationCase) -> CaseResult:
    context_text = "\n---\n".join(case.context) if case.context else "(empty)"
    system_prompt = (
        "You are an evaluation judge. Score the assistant's answer against the retrieved "
        "context on three rubrics, all bounded [0.0, 1.0].\n\n"
        f"  faithfulness          — {RUBRICS['faithfulness']}\n"
        f"  relevancy             — {RUBRICS['relevancy']}\n"
        f"  contextual_precision  — {RUBRICS['contextual_precision']}\n\n"
        'Respond with a single JSON object: {"faithfulness": <float>, "relevancy": <float>, '
        '"contextual_precision": <float>}. Nothing else.'
    )
    t0 = time.monotonic()
    response = await client.chat.completions.create(
        **_build_kwargs(
            config.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": f"Question: {case.query}\n\nRetrieved context:\n{context_text}\n\nAnswer: {case.answer}",
                },
            ],
            reasoning=config.reasoning,
            response_format={"type": "json_object"},
        )
    )
    latency_ms = (time.monotonic() - t0) * 1000
    content = (response.choices[0].message.content or "").strip() if response.choices else ""
    try:
        scores = JudgeScores.model_validate_json(content)
    except ValidationError, json.JSONDecodeError:
        scores = JudgeScores(faithfulness=0.0, relevancy=0.0, contextual_precision=0.0)
    usage = response.usage
    return CaseResult(
        case_id=case.case_id,
        scores=scores,
        latency_ms=latency_ms,
        prompt_tokens=usage.prompt_tokens if usage else 0,
        completion_tokens=usage.completion_tokens if usage else 0,
    )


async def run_config(client: AsyncOpenAI, config: JudgeConfig) -> ConfigResult:
    judge_fn = judge_1call if config.consolidated else judge_3calls
    try:
        case_results = await asyncio.gather(*[judge_fn(client, config, c) for c in CALIBRATION_CASES])
        return ConfigResult(label=config.label, case_results=list(case_results))
    except Exception as exc:
        return ConfigResult(label=config.label, error=f"{type(exc).__name__}: {exc}")


def _abs_err(actual: JudgeScores, case: CalibrationCase) -> tuple[float, float, float]:
    return (
        abs(actual.faithfulness - case.expected_f),
        abs(actual.relevancy - case.expected_r),
        abs(actual.contextual_precision - case.expected_p),
    )


def print_report(results: list[ConfigResult]) -> None:
    expected_by_id = {c.case_id: c for c in CALIBRATION_CASES}

    print("\n" + "=" * 100)
    print("  JUDGE CALIBRATION — per-case scores vs expected")
    print("=" * 100)

    for res in results:
        print(f"\n  Config: {res.label}")
        if res.error:
            print(f"    ❌ {res.error}")
            continue
        print(
            f"    {'case':25s}  {'F act/exp':12s}  {'R act/exp':12s}  {'P act/exp':12s}  {'|err|':>7s}  {'lat-ms':>7s}"
        )
        print(f"    {'─' * 25}  {'─' * 12}  {'─' * 12}  {'─' * 12}  {'─' * 7}  {'─' * 7}")
        total_err = 0.0
        total_lat = 0.0
        total_p_in = 0
        total_p_out = 0
        for cr in res.case_results:
            case = expected_by_id[cr.case_id]
            ef, er, ep = _abs_err(cr.scores, case)
            err = ef + er + ep
            total_err += err
            total_lat += cr.latency_ms
            total_p_in += cr.prompt_tokens
            total_p_out += cr.completion_tokens
            print(
                f"    {cr.case_id:25s}  "
                f"{cr.scores.faithfulness:.2f}/{case.expected_f:.2f}    "
                f"{cr.scores.relevancy:.2f}/{case.expected_r:.2f}    "
                f"{cr.scores.contextual_precision:.2f}/{case.expected_p:.2f}    "
                f"{err:>7.2f}  {cr.latency_ms:>7.0f}"
            )
        n = len(res.case_results)
        print(f"    {'─' * 25}  {'─' * 12}  {'─' * 12}  {'─' * 12}  {'─' * 7}  {'─' * 7}")
        print(f"    {'TOTAL':25s}  {'':12s}  {'':12s}  {'':12s}  {total_err:>7.2f}  {total_lat:>7.0f}")
        print(
            f"    Mean abs error per metric: {total_err / (3 * n):.3f}  |  Tokens: {total_p_in} in + {total_p_out} out"
        )

    # Ranking — lower mean-abs-error is better. Ties broken by latency.
    ranked = []
    for res in results:
        if res.error or not res.case_results:
            continue
        n = len(res.case_results)
        total_err = sum(sum(_abs_err(cr.scores, expected_by_id[cr.case_id])) for cr in res.case_results)
        total_lat = sum(cr.latency_ms for cr in res.case_results)
        ranked.append((res.label, total_err / (3 * n), total_lat / n))
    ranked.sort(key=lambda x: (x[1], x[2]))

    print("\n" + "=" * 100)
    print("  RANKING (lower mean-abs-error = closer to expected; latency = mean per case)")
    print("=" * 100)
    print(f"\n  {'rank':>4s}  {'config':25s}  {'mean-abs-err':>13s}  {'mean-latency-ms':>16s}")
    print(f"  {'─' * 4}  {'─' * 25}  {'─' * 13}  {'─' * 16}")
    for i, (label, mae, lat) in enumerate(ranked, 1):
        marker = " ★" if i == 1 else "  "
        print(f"  {i:>4d}{marker}{label:25s}  {mae:>13.3f}  {lat:>16.0f}")


async def main() -> None:
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        print("❌ OPENROUTER_API_KEY not set")
        sys.exit(1)

    print(f"Calibration cases: {len(CALIBRATION_CASES)}")
    print(f"Judge configs:     {len(CONFIGS)}")
    print(
        f"Total judge calls: ~{len(CALIBRATION_CASES) * sum(3 if not c.consolidated else 1 for c in CONFIGS)} (run in parallel)"
    )

    client = AsyncOpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL, max_retries=5, timeout=120.0)

    t0 = time.monotonic()
    results = await asyncio.gather(*[run_config(client, c) for c in CONFIGS])
    elapsed = time.monotonic() - t0
    print(f"\nElapsed: {elapsed:.1f}s")

    print_report(list(results))


if __name__ == "__main__":
    asyncio.run(main())
