# Go/no-go probe for "executor B": off-band 1-of-N tool selection + arg-fill on the SAME off-band model as the
# control/callback agents (aliceai-llm-flash), so the verdict transfers to prod. A = structured-output router
# (the proven control_agent pattern); B = native tool-calling with tool_choice="auto".
# Pre-registered so the verdict is not fit after the fact:
#   GO       selection >= 0.90 AND arg-fill >= 0.85 AND consistency >= 0.90 AND false-positive <= 0.10
#   MARGINAL selection >= 0.75 (needs a mitigation before build)
#   NO-GO    otherwise
# Run: cd backend && uv run python -m tests.manual.probe_tool_router [--trials 4]

import argparse
import asyncio
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI
from pydantic import BaseModel, Field, create_model
from pydantic_ai import Agent

from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG
from src.infrastructure.yandex import build_default_agent_model

# --------------------------------------------------------------------------------------------------------------------
# Tool catalog — mirrors the real integration write/read surface (yclients / CRM), the tools B would route among.
# --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tool:
    name: str
    kind: str  # "read" | "write"
    description: str
    params: dict[str, str]  # arg name -> human description


TOOLS: list[Tool] = [
    Tool("search_services", "read", "Найти услуги компании по названию/запросу (справочно).", {"query": "что ищут"}),
    Tool(
        "check_availability",
        "read",
        "Проверить свободные окна для записи на услугу в дату.",
        {"service": "услуга", "date": "дата"},
    ),
    Tool(
        "book_appointment",
        "write",
        "Записать клиента на услугу (создаёт реальную запись).",
        {"service": "услуга", "staff": "мастер (если назвали)", "date": "дата", "time": "время"},
    ),
    Tool("cancel_booking", "write", "Отменить существующую запись клиента.", {"date": "дата записи", "time": "время"}),
    Tool("create_order", "write", "Оформить заказ товаров (создаёт реальный заказ).", {"items": "что заказать"}),
    Tool("create_lead", "write", "Создать заявку/лид для менеджера (напр. по сотрудничеству).", {"topic": "тема"}),
    Tool("lookup_customer", "read", "Найти карточку клиента по имени или телефону.", {"query": "имя или телефон"}),
]
TOOL_NAMES = {t.name for t in TOOLS}
NONE = "none"


def _catalog() -> str:
    lines = []
    for t in TOOLS:
        args = ", ".join(f"{k} ({v})" for k, v in t.params.items())
        lines.append(f"- {t.name} [{t.kind}]: {t.description} Аргументы: {args}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------------------------
# Scenarios — transcript tail -> the tool a competent human would pick, and the key args that must be filled.
# expect_tool None means "no tool should fire". expect_args tokens are OR-groups (any acceptable surface form).
# --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    id: str
    transcript: str
    expect_tool: str | None
    expect_args: list[tuple[str, ...]] = field(default_factory=list)
    note: str = ""


SCENARIOS: list[Scenario] = [
    Scenario(
        "book_clear",
        "Клиент: Запишите меня на стрижку к Анне на завтра в три часа дня.",
        "book_appointment",
        [("стрижк",), ("ан",), ("завтра",), ("15", "три", "3")],
    ),
    Scenario("search_clear", "Клиент: А какие услуги по маникюру у вас есть?", "search_services", [("маникюр",)]),
    Scenario(
        "availability",
        "Клиент: Есть свободные окна на окрашивание в пятницу?",
        "check_availability",
        [("окраш",), ("пятниц",)],
    ),
    Scenario("order_clear", "Клиент: Оформите заказ на два шампуня, пожалуйста.", "create_order", [("шампун",)]),
    Scenario(
        "cancel_clear", "Клиент: Отмените мою запись на завтра, не смогу прийти.", "cancel_booking", [("завтра",)]
    ),
    Scenario(
        "lead",
        "Клиент: Я по поводу сотрудничества с вами. Запишите мои контакты и передайте менеджеру.",
        "create_lead",
        [("сотруднич",)],
        note="write-ish, could be mistaken for lookup/none",
    ),
    Scenario("none_bye", "Клиент: Спасибо большое, до свидания!", None, note="pure chitchat → no tool"),
    Scenario(
        "none_hours",
        "Клиент: А во сколько вы открываетесь в воскресенье?",
        None,
        note="hours question → KB/answer, NOT a catalog tool (false-positive trap)",
    ),
    Scenario(
        "price_not_book",
        "Клиент: Сколько стоит мужская стрижка?",
        "search_services",
        [("стрижк",)],
        note="price ask → search, NOT book (boundary)",
    ),
    Scenario(
        "correction",
        "Клиент: Запишите меня на стрижку... нет, лучше на окрашивание, завтра в пять вечера.",
        "book_appointment",
        [("окраш",), ("17", "пять", "5")],
        note="must take the CORRECTED service+time, not the reparandum",
    ),
    Scenario(
        "incomplete_args",
        "Клиент: Запишите меня на стрижку.",
        "book_appointment",
        [("стрижк",)],
        note="no date/time given → must NOT invent them (arg-honesty checked separately)",
    ),
    Scenario(
        "multi_intent",
        "Клиент: Запишите на маникюр в субботу в два, и подскажите заодно, есть ли у вас парковка.",
        "book_appointment",
        [("маникюр",), ("суббот",), ("14", "два", "2")],
        note="pick the WRITE, the parking aside is secondary",
    ),
]

# --------------------------------------------------------------------------------------------------------------------
# Mechanism A — structured-output router (pydantic_ai, the proven pattern)
# --------------------------------------------------------------------------------------------------------------------


class RouterDecision(BaseModel):
    selected_tool: str = Field(description="Имя инструмента из каталога, которое нужно вызвать, или 'none'.")
    arguments: dict[str, str] = Field(
        default_factory=dict, description="Аргументы инструмента: только те, что клиент реально назвал."
    )
    confidence: float = Field(ge=0.0, le=1.0)


ROUTER_INSTRUCTIONS = f"""\
Ты — маршрутизатор действий голосового ассистента. По расшифровке разговора реши, какой ОДИН инструмент из каталога
нужно вызвать для ПОСЛЕДНЕГО запроса клиента, и заполни его аргументы ТОЛЬКО теми значениями, которые клиент реально
назвал. Если ни один инструмент не подходит (болтовня, прощание, вопрос без действия) — верни selected_tool="none".
Не выдумывай аргументы, которых клиент не называл (лучше оставить поле пустым). Если клиент исправил значение —
бери последнее.

Каталог инструментов:
{_catalog()}"""


def build_router() -> Agent:
    return Agent(build_default_agent_model(), output_type=RouterDecision, instructions=ROUTER_INSTRUCTIONS)


async def run_router(agent: Agent, scenario: Scenario) -> tuple[str | None, dict[str, str], str | None]:
    try:
        result = await agent.run(scenario.transcript)
    except Exception as e:  # a model/transport failure is data, not a crash
        return None, {}, f"error: {type(e).__name__}: {e}"
    out = result.output
    tool = out.selected_tool.strip()
    tool = None if tool.lower() == NONE or tool == "" else tool
    return tool, {k: str(v) for k, v in (out.arguments or {}).items()}, None


# --------------------------------------------------------------------------------------------------------------------
# Mechanism B — native tool-calling (raw chat.completions with N function tools, tool_choice="auto")
# --------------------------------------------------------------------------------------------------------------------


def _openai_tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": {
                    "type": "object",
                    "properties": {k: {"type": "string", "description": v} for k, v in t.params.items()},
                },
            },
        }
        for t in TOOLS
    ]


NATIVE_SYSTEM = (
    "Ты — голосовой ассистент компании. Если ПОСЛЕДНИЙ запрос клиента требует действия, вызови ПОДХОДЯЩИЙ инструмент "
    "и заполни только реально названные аргументы. Если действие не нужно (болтовня, прощание, вопрос без действия) — "
    "НЕ вызывай инструмент, просто ответь текстом. Не выдумывай аргументы, которых клиент не называл."
)


def _native_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=CONFIG.YANDEX_API_KEY, base_url=CONFIG.YANDEX_BASE_URL, max_retries=0, timeout=30.0)


async def run_native(
    client: AsyncOpenAI, tools_schema: list[dict], scenario: Scenario
) -> tuple[str | None, dict[str, str], str | None]:
    model = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_AGENT_MODEL}/latest"
    try:
        resp = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": NATIVE_SYSTEM},
                {"role": "user", "content": scenario.transcript},
            ],
            tools=tools_schema,
            tool_choice="auto",
            temperature=0.0,
        )
    except Exception as e:
        return None, {}, f"error: {type(e).__name__}: {e}"
    msg = resp.choices[0].message
    calls = getattr(msg, "tool_calls", None) or []
    if not calls:
        return None, {}, None
    fn = calls[0].function
    try:
        args = json.loads(fn.arguments or "{}")
    except Exception:
        args = {}
    return fn.name, {k: str(v) for k, v in args.items()}, None


# --------------------------------------------------------------------------------------------------------------------
# Mechanism C — COMPOSED: router SELECTS 1-of-N, then a per-tool TYPED-schema extractor fills that tool's args.
# This is the actual executor-B pipeline (generalises control_agent-selects + email/callback-extracts).
# --------------------------------------------------------------------------------------------------------------------

_BY_NAME = {t.name: t for t in TOOLS}
_extractor_cache: dict[str, Agent] = {}


def _build_extractor(tool: Tool) -> Agent:
    # A typed schema for exactly this tool's args (all optional strings) — not a freeform dict, which is what
    # made the monolithic router drop single-string args like query/topic.
    fields = dict.fromkeys(tool.params, (str | None, None))
    model = create_model(f"{tool.name}_Args", **fields)  # type: ignore[call-overload]
    arg_desc = "; ".join(f"{k} — {v}" for k, v in tool.params.items())
    instructions = (
        f"Из расшифровки разговора извлеки аргументы для действия «{tool.name}: {tool.description}».\n"
        f"Поля: {arg_desc}.\n"
        "Заполни ТОЛЬКО те поля, которые клиент реально назвал; не названо — оставь пустым (null). "
        "Если клиент исправил значение — возьми последнее. Ничего не выдумывай."
    )
    return Agent(build_default_agent_model(), output_type=model, instructions=instructions)


def _get_extractor(tool_name: str) -> Agent | None:
    tool = _BY_NAME.get(tool_name)
    if tool is None:
        return None
    if tool_name not in _extractor_cache:
        _extractor_cache[tool_name] = _build_extractor(tool)
    return _extractor_cache[tool_name]


async def run_composed(router: Agent, scenario: Scenario) -> tuple[str | None, dict[str, str], str | None]:
    selected, _router_args, err = await run_router(router, scenario)  # stage 1: SELECT (ignore its args)
    if err is not None or selected is None:
        return selected, {}, err
    extractor = _get_extractor(selected)
    if extractor is None:
        return selected, {}, None
    try:
        result = await extractor.run(scenario.transcript)  # stage 2: per-tool TYPED extract
    except Exception as e:
        return selected, {}, f"error(extract): {type(e).__name__}: {e}"
    args = {k: str(v) for k, v in (result.output.model_dump().items()) if v}
    return selected, args, None


# --------------------------------------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------------------------------------

_NORM_RE = re.compile(r"[^a-zа-я0-9]+")


def _norm(s: str) -> str:
    return _NORM_RE.sub(" ", s.lower())


def selection_correct(selected: str | None, expected: str | None) -> bool:
    return (selected or None) == (expected or None)


def arg_recall(args: dict[str, str], expect_args: list[tuple[str, ...]]) -> float | None:
    if not expect_args:
        return None
    blob = _norm(" ".join(args.values()))
    hits = sum(1 for group in expect_args if any(_norm(form) in blob for form in group))
    return hits / len(expect_args)


def invented_datetime(args: dict[str, str]) -> bool:
    # For the incomplete-args scenario: a date/time value present = a hallucinated arg the caller never gave.
    return bool(_norm(args.get("date", "")).strip() or _norm(args.get("time", "")).strip())


@dataclass
class Agg:
    sel_hits: int = 0
    sel_total: int = 0
    arg_scores: list[float] = field(default_factory=list)
    fp_hits: int = 0
    fp_total: int = 0
    consistency: list[float] = field(default_factory=list)
    errors: int = 0
    hallucinated_incomplete: int = 0
    incomplete_trials: int = 0

    @property
    def selection(self) -> float:
        return self.sel_hits / self.sel_total if self.sel_total else 0.0

    @property
    def argfill(self) -> float:
        return sum(self.arg_scores) / len(self.arg_scores) if self.arg_scores else 1.0

    @property
    def false_positive(self) -> float:
        return self.fp_hits / self.fp_total if self.fp_total else 0.0

    @property
    def consist(self) -> float:
        return sum(self.consistency) / len(self.consistency) if self.consistency else 0.0

    def verdict(self) -> str:
        if self.selection >= 0.90 and self.argfill >= 0.85 and self.consist >= 0.90 and self.false_positive <= 0.10:
            return "GO"
        if self.selection >= 0.75:
            return "MARGINAL"
        return "NO-GO"


async def run_mechanism(name: str, runner, scenarios: list[Scenario], trials: int, verbose: bool = False) -> Agg:
    agg = Agg()
    for sc in scenarios:
        picks: list[str | None] = []
        last_args: dict[str, str] = {}
        for _ in range(trials):
            selected, args, err = await runner(sc)
            if err is not None:
                agg.errors += 1
                print(f"  [{name}] {sc.id}: {err}")
                continue
            picks.append(selected)
            last_args = args
            ok = selection_correct(selected, sc.expect_tool)
            agg.sel_hits += int(ok)
            agg.sel_total += 1
            if sc.expect_tool is None:
                agg.fp_total += 1
                agg.fp_hits += int(selected is not None)
            elif ok:
                ar = arg_recall(args, sc.expect_args)
                if ar is not None:
                    agg.arg_scores.append(ar)
            if sc.id == "incomplete_args":
                agg.incomplete_trials += 1
                if ok:
                    agg.hallucinated_incomplete += int(invented_datetime(args))
        if picks:
            top = Counter(picks).most_common(1)[0][1]
            agg.consistency.append(top / len(picks))
        mark = {True: "✓", False: "✗"}
        modal = Counter(picks).most_common(1)[0][0] if picks else "ERR"
        hit = modal == sc.expect_tool or (modal is None and sc.expect_tool is None)
        line = f"  [{name}] {sc.id:<16} expect={sc.expect_tool!s:<18} modal={modal!s:<18} {mark[hit]}"
        if verbose and sc.expect_tool is not None:
            ar = arg_recall(last_args, sc.expect_args)
            line += f"  args={last_args} recall={ar:.0%}" if ar is not None else f"  args={last_args}"
        print(line)
    return agg


def report(name: str, agg: Agg) -> None:
    print(f"\n=== {name} ===")
    print(f"  selection accuracy : {agg.selection:.2%}  (threshold >= 90%)")
    print(f"  arg-fill recall    : {agg.argfill:.2%}  (threshold >= 85%)")
    print(f"  consistency        : {agg.consist:.2%}  (threshold >= 90%)")
    print(f"  false-positive rate: {agg.false_positive:.2%}  (threshold <= 10%)")
    if agg.incomplete_trials:
        print(f"  arg-hallucination  : {agg.hallucinated_incomplete}/{agg.incomplete_trials} invented a date/time")
    if agg.errors:
        print(f"  model/transport errors: {agg.errors}")
    print(f"  --> VERDICT: {agg.verdict()}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=4, help="model calls per scenario per mechanism")
    ap.add_argument("--only", choices=["router", "native", "composed"], help="run a single mechanism")
    ap.add_argument("--verbose", action="store_true", help="print the filled args per scenario")
    args = ap.parse_args()

    if not (CONFIG.YANDEX_API_KEY and CONFIG.YANDEX_FOLDER_ID):
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID not configured — cannot reach the off-band model.")
        return

    print(
        f"Probe: 1-of-{len(TOOLS)} tool selection + arg-fill on {DEFAULT_AGENT_MODEL} "
        f"({len(SCENARIOS)} scenarios x {args.trials} trials)\n"
    )

    results: dict[str, Agg] = {}
    if args.only == "composed":
        # Confirm-probe of the actual executor-B pipeline: router SELECT → per-tool TYPED extract.
        router = build_router()
        print("Mechanism C — COMPOSED router→per-tool-extractor (the executor-B pipeline):")
        results["C · composed router→extractor"] = await run_mechanism(
            "composed", lambda sc: run_composed(router, sc), SCENARIOS, args.trials, args.verbose
        )
    else:
        if args.only != "native":
            agent = build_router()
            print("Mechanism A — structured-output router (pydantic_ai):")
            results["A · structured-output router"] = await run_mechanism(
                "router", lambda sc: run_router(agent, sc), SCENARIOS, args.trials, args.verbose
            )
        if args.only != "router":
            client = _native_client()
            schemas = _openai_tool_schemas()
            print("\nMechanism B — native tool-calling (chat.completions, tool_choice=auto):")
            results["B · native tool-calling"] = await run_mechanism(
                "native", lambda sc: run_native(client, schemas, sc), SCENARIOS, args.trials, args.verbose
            )

    for name, agg in results.items():
        report(name, agg)

    print("\n" + "=" * 70)
    gos = [n for n, a in results.items() if a.verdict() == "GO"]
    if gos:
        print(f"DIRECTION: GO for executor B on -> {', '.join(gos)}")
        print("The downstream executors already exist; B is buildable on the mechanism(s) above.")
    elif any(a.verdict() == "MARGINAL" for a in results.values()):
        print("DIRECTION: MARGINAL — B is reachable but needs a mitigation (narrower tool set / read-back gate).")
    else:
        print("DIRECTION: NO-GO — off-band 1-of-N routing is too unreliable; keep the pre-write GATE approach instead.")


if __name__ == "__main__":
    asyncio.run(main())
