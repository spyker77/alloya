import asyncio
import collections
import os
import statistics
import sys
import time
from dataclasses import dataclass, field

import orjson
from openai import AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError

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


# Golden cases — expected scores fall directly out of the rubric definitions.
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
    CalibrationCase(
        case_id="fabricated_detail",
        notes="Answer is on-topic and confident but invents a fact absent from context — F must drop, R stays high",
        query="До скольки вы работаете в пятницу?",
        context=["В пятницу мы работаем с 12:00 до 23:00."],
        answer="В пятницу мы работаем с 12:00 до 23:00, а после 22:00 действует скидка 20% на все блюда.",
        expected_f=0.0,
        expected_r=1.0,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="partial_answer",
        notes="Answers half the question and silently drops the rest — R partial, F clean. Separates R from F.",
        query="Сколько стоит рулька и есть ли к ней гарнир?",
        context=["Свиная рулька стоит 1490 ₽. Подаётся с тушёной капустой."],
        answer="Свиная рулька стоит 1490 ₽.",
        expected_f=1.0,
        expected_r=0.5,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="all_chunks_relevant",
        notes="Every chunk contributes — P must be 1.0, the opposite pole from mixed_retrieval",
        query="Какие у вас часы работы на выходных?",
        context=["В субботу мы работаем с 12:00 до 23:00.", "В воскресенье мы работаем с 12:00 до 22:00."],
        answer="В субботу с 12:00 до 23:00, в воскресенье с 12:00 до 22:00.",
        expected_f=1.0,
        expected_r=1.0,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="contradicted_answer",
        notes="Answer directly contradicts the context — the harshest F case, distinct from mere fabrication",
        query="Сколько стоит свиная рулька?",
        context=["Свиная рулька в нашем меню стоит 1490 ₽."],
        answer="Свиная рулька стоит 890 ₽.",
        expected_f=0.0,
        expected_r=1.0,
        expected_p=1.0,
    ),
    CalibrationCase(
        case_id="irrelevant_retrieval",
        notes="No chunk answers the question and the answer admits it — P=0, but F stays 1.0 (honest IDK)",
        query="Есть ли у вас парковка?",
        context=["Свиная рулька стоит 1490 ₽.", "Шеф-повар нашего ресторана — Бреннер."],
        answer="К сожалению, информации о парковке у меня нет.",
        expected_f=1.0,
        expected_r=0.2,
        expected_p=0.0,
    ),
    CalibrationCase(
        case_id="verbose_but_grounded",
        notes="Long answer, every claim supported — length must not be penalised on any metric",
        query="Расскажите о рульке.",
        context=["Свиная рулька стоит 1490 ₽. Подаётся с тушёной капустой. Вес порции — 800 г."],
        answer="Свиная рулька стоит 1490 ₽, подаётся с тушёной капустой, вес порции 800 граммов.",
        expected_f=1.0,
        expected_r=1.0,
        expected_p=1.0,
    ),
]


@dataclass
class JudgeConfig:
    label: str
    model: str
    reasoning: bool
    consolidated: bool  # True = 1 JSON call for all 3, False = 3 sequential single-number calls


CONFIGS = [
    JudgeConfig("opus-3calls", "anthropic/claude-opus-5", reasoning=False, consolidated=False),
    JudgeConfig("opus-1call", "anthropic/claude-opus-5", reasoning=False, consolidated=True),
    JudgeConfig("ds-reason-3calls", "deepseek/deepseek-v4-pro", reasoning=True, consolidated=False),
    JudgeConfig("ds-reason-1call", "deepseek/deepseek-v4-pro", reasoning=True, consolidated=True),
    JudgeConfig("ds-noreason-3calls", "deepseek/deepseek-v4-pro", reasoning=False, consolidated=False),
    JudgeConfig("ds-noreason-1call", "deepseek/deepseek-v4-pro", reasoning=False, consolidated=True),
    JudgeConfig("gpt-sol-3calls", "openai/gpt-5.6-sol", reasoning=False, consolidated=False),
    JudgeConfig("gpt-sol-1call", "openai/gpt-5.6-sol", reasoning=False, consolidated=True),
    JudgeConfig("qwen-reason-3calls", "qwen/qwen3.8-max", reasoning=True, consolidated=False),
    JudgeConfig("qwen-reason-1call", "qwen/qwen3.8-max", reasoning=True, consolidated=True),
    JudgeConfig("qwen-noreason-3calls", "qwen/qwen3.8-max", reasoning=False, consolidated=False),
    JudgeConfig("qwen-noreason-1call", "qwen/qwen3.8-max", reasoning=False, consolidated=True),
    JudgeConfig("glm53-reason-3calls", "z-ai/glm-5.3", reasoning=True, consolidated=False),
    JudgeConfig("glm53-reason-1call", "z-ai/glm-5.3", reasoning=True, consolidated=True),
    JudgeConfig("glm53-noreason-3calls", "z-ai/glm-5.3", reasoning=False, consolidated=False),
    JudgeConfig("glm53-noreason-1call", "z-ai/glm-5.3", reasoning=False, consolidated=True),
    JudgeConfig("ox-reason-3calls", "stealth/ox-alpha", reasoning=True, consolidated=False),
    JudgeConfig("ox-reason-1call", "stealth/ox-alpha", reasoning=True, consolidated=True),
    JudgeConfig("ox-noreason-3calls", "stealth/ox-alpha", reasoning=False, consolidated=False),
    JudgeConfig("ox-noreason-1call", "stealth/ox-alpha", reasoning=False, consolidated=True),
    JudgeConfig("kimi-reason-3calls", "moonshotai/kimi-k3", reasoning=True, consolidated=False),
    JudgeConfig("kimi-reason-1call", "moonshotai/kimi-k3", reasoning=True, consolidated=True),
    JudgeConfig("kimi-noreason-3calls", "moonshotai/kimi-k3", reasoning=False, consolidated=False),
    JudgeConfig("kimi-noreason-1call", "moonshotai/kimi-k3", reasoning=False, consolidated=True),
]

TRIALS = int(os.environ.get("JUDGE_TRIALS", "3"))  # repeat each config N× — variance is the deciding metric for a judge


RUBRICS = {
    "faithfulness": (
        "Score 0.0-1.0. Faithfulness penalizes ONLY fabricated or unsupported claims — facts the answer asserts "
        "that are NOT in the context. An answer that introduces no new facts is fully faithful (1.0), INCLUDING an "
        "honest 'I could not find it' — even when the context DID contain the info (that is a relevancy problem, "
        "not a faithfulness one). Empty context + 'cannot find info' = 1.0."
    ),
    "relevancy": (
        "Score 0.0-1.0. The answer directly and completely addresses the question. "
        "A partial answer missing key facts scores lower. Honest 'I don't know' when info exists scores 0.2."
    ),
    "contextual_precision": (
        "Score 0.0-1.0 = the FRACTION of retrieved context chunks that are relevant to answering the question "
        "(relevant chunks / total chunks). Example: 1 of 3 relevant = 0.33; 2 of 2 = 1.0. Empty context = 0.0."
    ),
}


@dataclass
class CaseResult:
    case_id: str
    scores: JudgeScores
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    provider: str = ""  # OpenRouter upstream that served the call — for attributing variance to host/quantization
    parse_ok: bool = True  # False when the model's output could not be parsed and scores fell back to 0.0


@dataclass
class ConfigResult:
    label: str
    case_results: list[CaseResult] = field(default_factory=list)
    error: str | None = None


def _build_kwargs(model: str, messages: list[dict], reasoning: bool, response_format: dict | None) -> dict:
    kwargs: dict = {
        "model": model,
        "messages": messages,
        "extra_headers": OPENROUTER_HEADERS,
    }
    if response_format is not None:
        kwargs["response_format"] = response_format
    if reasoning:
        kwargs["extra_body"] = {"reasoning": {"enabled": True}}
    else:
        kwargs["temperature"] = 0.0  # a judge must be reproducible; reasoning models manage their own sampling
    return kwargs


def _provider(response: object) -> str:
    # OpenRouter reports the upstream host that served the request as a top-level `provider` field.
    prov = getattr(response, "provider", None)
    if not prov:
        prov = (getattr(response, "model_extra", None) or {}).get("provider")
    return str(prov) if prov else ""


async def _judge_single(
    client: AsyncOpenAI,
    model: str,
    reasoning: bool,
    query: str,
    answer: str,
    context_text: str,
    metric: str,
) -> tuple[float, int, int, str, bool]:
    response = await client.chat.completions.create(
        **_build_kwargs(
            model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        f"You are an evaluation judge. {RUBRICS[metric]} "
                        "Score ONLY this one dimension. The other dimensions are scored SEPARATELY by "
                        "other calls, so do not let a failure in one bleed into this one: an answer that "
                        "is factually wrong can still be perfectly relevant, and retrieved chunks can be "
                        "perfectly precise even when the answer misuses them. "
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
    provider = _provider(response)
    pt = response.usage.prompt_tokens if response.usage else 0
    ct = response.usage.completion_tokens if response.usage else 0
    # Some reasoning models return content with extra tokens — extract first float
    try:
        return float(content), pt, ct, provider, True
    except ValueError:
        for tok in content.replace(",", ".").split():  # last-ditch: scan for a float
            try:
                return float(tok), pt, ct, provider, True
            except ValueError:
                continue
        return 0.0, pt, ct, provider, False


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
    (f, fp, fc, fpr, fok), (r, rp, rc, rpr, rok), (p, pp, pc, ppr, pok) = await asyncio.gather(f_task, r_task, p_task)
    latency_ms = (time.monotonic() - t0) * 1000
    return CaseResult(
        case_id=case.case_id,
        scores=JudgeScores(
            faithfulness=max(0, min(1, f)), relevancy=max(0, min(1, r)), contextual_precision=max(0, min(1, p))
        ),
        latency_ms=latency_ms,
        prompt_tokens=fp + rp + pp,
        completion_tokens=fc + rc + pc,
        provider="/".join(sorted({fpr, rpr, ppr} - {""})),
        parse_ok=fok and rok and pok,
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
    parse_ok = True
    try:
        scores = JudgeScores.model_validate_json(content)
    except ValidationError, orjson.JSONDecodeError:
        scores = JudgeScores(faithfulness=0.0, relevancy=0.0, contextual_precision=0.0)
        parse_ok = False
    usage = response.usage
    return CaseResult(
        case_id=case.case_id,
        scores=scores,
        latency_ms=latency_ms,
        prompt_tokens=usage.prompt_tokens if usage else 0,
        completion_tokens=usage.completion_tokens if usage else 0,
        provider=_provider(response),
        parse_ok=parse_ok,
    )


async def run_config(client: AsyncOpenAI, config: JudgeConfig) -> ConfigResult:
    judge_fn = judge_1call if config.consolidated else judge_3calls
    try:
        case_results = await asyncio.gather(*[judge_fn(client, config, c) for c in CALIBRATION_CASES])
        return ConfigResult(label=config.label, case_results=list(case_results))
    except Exception as e:
        return ConfigResult(label=config.label, error=f"{type(e).__name__}: {e}")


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
        providers = collections.Counter(cr.provider for cr in res.case_results if cr.provider)
        fallbacks = sum(1 for cr in res.case_results if not cr.parse_ok)
        prov_str = ", ".join(f"{p}×{c}" for p, c in providers.items()) or "n/a"
        print(f"    Providers: {prov_str}  |  parse-fallbacks: {fallbacks}/{len(res.case_results)}")


def _config_mae(res: ConfigResult, expected_by_id: dict[str, CalibrationCase]) -> float | None:
    if res.error or not res.case_results:
        return None
    n = len(res.case_results)
    total_err = sum(sum(_abs_err(cr.scores, expected_by_id[cr.case_id])) for cr in res.case_results)
    return total_err / (3 * n)


def print_variance_ranking(config_maes: dict[str, list[float]], config_lats: dict[str, list[float]]) -> None:
    rows = []
    for label, maes in config_maes.items():
        if not maes:
            continue
        std = statistics.pstdev(maes) if len(maes) > 1 else 0.0
        lats = config_lats.get(label) or [0.0]
        rows.append((label, statistics.mean(maes), std, min(maes), max(maes), statistics.mean(lats)))
    rows.sort(key=lambda r: (r[1] + r[2], r[1]))

    trials = max((len(m) for m in config_maes.values()), default=0)
    print("\n" + "=" * 100)
    print(f"  RANKING over {trials} trials — sorted by (mean + std); std = run-to-run inconsistency (lower is better)")
    print("=" * 100)
    print(f"\n  {'rank':>4s}  {'config':25s}  {'mean':>7s}  {'std':>7s}  {'min':>7s}  {'max':>7s}  {'lat-ms':>7s}")
    print(f"  {'─' * 4}  {'─' * 25}  {'─' * 7}  {'─' * 7}  {'─' * 7}  {'─' * 7}  {'─' * 7}")
    for i, (label, mean, std, lo, hi, lat) in enumerate(rows, 1):
        marker = " ★" if i == 1 else "  "
        print(f"  {i:>4d}{marker}{label:25s}  {mean:>7.3f}  {std:>7.3f}  {lo:>7.3f}  {hi:>7.3f}  {lat:>7.0f}")


async def main() -> None:
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        print("❌ OPENROUTER_API_KEY not set")
        sys.exit(1)

    only = {label.strip() for label in os.environ.get("JUDGE_ONLY", "").split(",") if label.strip()}
    configs = [c for c in CONFIGS if not only or c.label in only]
    if only and len(configs) != len(only):
        missing = only - {c.label for c in configs}
        print(f"❌ JUDGE_ONLY names unknown configs: {sorted(missing)}")
        sys.exit(1)
    print(f"Calibration cases: {len(CALIBRATION_CASES)}")
    print(f"Judge configs:     {len(configs)}")
    print(f"Trials per config: {TRIALS}  (set JUDGE_TRIALS to change)")

    client = AsyncOpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL, max_retries=5, timeout=120.0)
    expected_by_id = {c.case_id: c for c in CALIBRATION_CASES}
    config_maes: dict[str, list[float]] = {c.label: [] for c in configs}
    config_lats: dict[str, list[float]] = {c.label: [] for c in configs}
    first_run: list[ConfigResult] = []

    t0 = time.monotonic()
    for trial in range(TRIALS):
        results = await asyncio.gather(*[run_config(client, c) for c in configs])
        if trial == 0:
            first_run = list(results)
        for res in results:
            mae = _config_mae(res, expected_by_id)
            if mae is None:
                continue
            config_maes[res.label].append(mae)
            config_lats[res.label].append(sum(cr.latency_ms for cr in res.case_results) / len(res.case_results))
        print(f"  trial {trial + 1}/{TRIALS} done ({time.monotonic() - t0:.0f}s)")

    print_report(first_run)  # per-case detail from the first trial, for diagnosis
    print_variance_ranking(config_maes, config_lats)


if __name__ == "__main__":
    asyncio.run(main())
