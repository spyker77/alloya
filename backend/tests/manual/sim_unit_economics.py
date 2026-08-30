import argparse
import math
import sys
from dataclasses import dataclass, replace

from src.ai.models import (
    DEFAULT_AGENT_MODEL,
    MODEL_REGISTRY,
    STREAMING_STT_MODEL,
    SYNTHESIS_CHARS_PER_REQUEST,
    SYNTHESIS_MODEL,
    Unit,
    price_usage,
)
from src.config import CONFIG
from src.enums.common import CurrencyEnum
from src.services.exolve_pricing import exolve_call_cost_rub
from src.services.plan_catalog import PLAN_CATALOG, PlanSpec


def assert_rub_only() -> None:
    # A USD-priced default model would silently break the "everything is RUB" invariant above.
    for model in (CONFIG.REALTIME_MODEL, DEFAULT_AGENT_MODEL):
        if MODEL_REGISTRY[model].currency is not CurrencyEnum.RUB:
            raise RuntimeError(f"{model} is not RUB-priced; this simulator's no-FX invariant no longer holds")


assert_rub_only()

YANDEX_PRICING_URL = "https://aistudio.yandex.ru/docs/ru/ai-studio/pricing"
SPEECHKIT_PRICING_URL = "https://aistudio.yandex.ru/docs/ru/speechkit/pricing"
EXOLVE_VOICE_URL = "https://exolve.ru/tariffs/voice/"
EXOLVE_NUMBERS_URL = "https://exolve.ru/tariffs/phones/"
EXOLVE_VOIP_TARIFF_URL = "https://exolve.ru/uploads/VOIP_Exolve_01_01_2026_ea93fe2f76.pdf"
TIMEWEB_SERVERS_URL = "https://timeweb.cloud/services/cloud-servers"

# Sample numbers used only to reach the right branch of the production rate table.
MOBILE_SAMPLE_NUMBER = "+79001234567"
MOSCOW_SAMPLE_NUMBER = "+74951234567"

# Yandex TTS v3 bills per request, one unit per 250 characters — read from the production
# registry so the model and the meter can never quote different prices.
SPEECHKIT_RUB_PER_REQUEST = MODEL_REGISTRY[SYNTHESIS_MODEL].rates[Unit.SYNTHESIS_REQUEST]
SPEECHKIT_CHARS_PER_UNIT = SYNTHESIS_CHARS_PER_REQUEST
STT_BLOCK_SECONDS = 15
TRANSCRIBED_LEGS_PER_CALL = 2

LIVEKIT_VM_RUB_MONTHLY = 1062.0


@dataclass(frozen=True)
class Rate:
    label: str
    value: float
    unit: str
    source: str


def registry_rate(model_id: str, unit: Unit) -> float:
    return MODEL_REGISTRY[model_id].rates[unit]


# Every rate below was read off the vendor's own price page today and matched against the constant we ship.
VERIFIED_RATES: tuple[Rate, ...] = (
    Rate(
        "Streaming STT (per leg)",
        registry_rate(STREAMING_STT_MODEL, Unit.INPUT_AUDIO_SECOND),
        "₽/sec",
        f"{SPEECHKIT_PRICING_URL} — «Потоковое распознавание 0,1626 ₽» за 15 секунд ОДНОКАНАЛЬНОГО аудио; "
        "streaming bills «по правилам тарификации синхронного распознавания»",
    ),
    Rate(
        "Realtime input audio",
        registry_rate(CONFIG.REALTIME_MODEL, Unit.INPUT_AUDIO_SECOND),
        "₽/sec",
        f"{YANDEX_PRICING_URL} — «Входящее аудио, за 1 секунду 0,0264 ₽»",
    ),
    Rate(
        "Realtime output audio",
        registry_rate(CONFIG.REALTIME_MODEL, Unit.OUTPUT_AUDIO_SECOND),
        "₽/sec",
        f"{YANDEX_PRICING_URL} — «Исходящее аудио, за 1 секунду 0,0203 ₽»",
    ),
    Rate(
        "Realtime input text",
        registry_rate(CONFIG.REALTIME_MODEL, Unit.INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Speech Realtime 260528, 0,1 ₽ / 1000 вх. токенов",
    ),
    Rate(
        "Realtime cached input text",
        registry_rate(CONFIG.REALTIME_MODEL, Unit.CACHED_INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Speech Realtime 260528, 0,025 ₽ / 1000 кеш. токенов",
    ),
    Rate(
        "Realtime output text",
        registry_rate(CONFIG.REALTIME_MODEL, Unit.OUTPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Speech Realtime 260528, 0,2 ₽ / 1000 исх. токенов",
    ),
    Rate(
        "Off-band agent input text",
        registry_rate(DEFAULT_AGENT_MODEL, Unit.INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Alice AI LLM Flash, 0,1 ₽ / 1000 вх. токенов",
    ),
    Rate(
        "Off-band agent output text",
        registry_rate(DEFAULT_AGENT_MODEL, Unit.OUTPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Alice AI LLM Flash, 0,2 ₽ / 1000 исх. токенов",
    ),
    Rate(
        "file_search request",
        registry_rate(DEFAULT_AGENT_MODEL, Unit.FILE_SEARCH_REQUEST),
        "₽/request",
        f"{YANDEX_PRICING_URL} — «Инструмент поиска по файлам 300 ₽ / 1000 запросов»",
    ),
    Rate(
        "SpeechKit TTS v3",
        SPEECHKIT_RUB_PER_REQUEST,
        "₽/250 chars",
        f"{SPEECHKIT_PRICING_URL} — «Синтез с использованием API v3, за запрос 0,1626 ₽»",
    ),
    Rate(
        "Exolve outbound RU mobile",
        exolve_call_cost_rub(MOBILE_SAMPLE_NUMBER, 60),
        "₽/min",
        f"{EXOLVE_VOIP_TARIFF_URL} — «79 Россия мобильные … 1,76» руб./минута с учетом НДС",
    ),
    Rate(
        "Exolve outbound Moscow landline",
        exolve_call_cost_rub(MOSCOW_SAMPLE_NUMBER, 60),
        "₽/min",
        f"{EXOLVE_VOIP_TARIFF_URL} — «7495 Москва 0,85» руб./минута с учетом НДС",
    ),
    Rate(
        "Exolve DID rental (Без категории)",
        210.0,
        "₽/month",
        f"{EXOLVE_NUMBERS_URL} — «Без категории … Абонентская плата в месяц 210 ₽ с учётом НДС»",
    ),
    Rate(
        "Exolve DID setup (Без категории)",
        990.0,
        "₽ one-off",
        f"{EXOLVE_NUMBERS_URL} — «Без категории … Стоимость подключения 990 ₽ с НДС»",
    ),
    Rate(
        "Exolve inbound to 8-800",
        3.05,
        "₽/min",
        f"{EXOLVE_VOICE_URL} — «Входящие вызовы на номера 8-800 … 3,05 ₽ с учётом НДС». "
        "This is the ONLY inbound per-minute price Exolve publishes; we rent городские/мобильные DIDs.",
    ),
    Rate(
        "LiveKit media-edge VM",
        LIVEKIT_VM_RUB_MONTHLY,
        "₽/month",
        f"{TIMEWEB_SERVERS_URL} — «Cloud MSK 50 … 1 062 ₽/мес» (2 vCPU / 4 ГБ / 50 ГБ NVMe)",
    ),
)


@dataclass(frozen=True)
class Assumptions:
    chars_per_token: float

    system_prompt_chars: int

    control_runs_per_caller_turn: float

    # Yandex: «Кеширование … не гарантируется». False = price every prefix at full input rate.
    prompt_cache_works: bool

    barge_in_waste_fraction: float

    # SpeechKit lines the control plane speaks per call (goodbye is near-universal; KB/callback add more).
    tts_requests_per_call: float

    tts_chars_per_line: float

    # Post-call agents. Fraud is unconditional; reflection is behind self_improve_enabled.
    reflection_enabled: bool

    acquiring_fee_pct: float

    # Обязательная маркировка звонков: billed per outbound DIAL, unanswered attempts included,
    # so the per-connected-call cost is the dial fee divided by the answer rate.
    markirovka_rub_per_dial: float

    outbound_answer_rate: float

    inbound_rub_per_minute: float

    # UNVERIFIED — nothing in the repo prices any of this. See print_founder_inputs() for the spec list.
    platform_infra_rub_monthly: float

    storage_rub_per_call_minute: float


def central_assumptions() -> Assumptions:
    return Assumptions(
        chars_per_token=3.4,
        system_prompt_chars=12_000,
        control_runs_per_caller_turn=1.12,
        prompt_cache_works=True,
        barge_in_waste_fraction=0.08,
        tts_requests_per_call=2.0,
        tts_chars_per_line=180.0,
        reflection_enabled=True,
        acquiring_fee_pct=3.0,
        markirovka_rub_per_dial=0.30,
        outbound_answer_rate=0.40,
        inbound_rub_per_minute=0.0,
        platform_infra_rub_monthly=30_000.0,
        storage_rub_per_call_minute=0.02,
    )


def optimistic_assumptions() -> Assumptions:
    return replace(
        central_assumptions(),
        chars_per_token=4.0,
        system_prompt_chars=9_000,
        control_runs_per_caller_turn=1.0,
        prompt_cache_works=True,
        barge_in_waste_fraction=0.0,
        tts_requests_per_call=1.0,
        tts_chars_per_line=120.0,
        reflection_enabled=False,
        acquiring_fee_pct=1.5,
        markirovka_rub_per_dial=0.30,
        outbound_answer_rate=0.70,
        inbound_rub_per_minute=0.0,
        platform_infra_rub_monthly=20_000.0,
        storage_rub_per_call_minute=0.01,
    )


def pessimistic_assumptions() -> Assumptions:
    return replace(
        central_assumptions(),
        chars_per_token=2.8,
        system_prompt_chars=16_000,
        control_runs_per_caller_turn=2.5,
        prompt_cache_works=False,
        barge_in_waste_fraction=0.15,
        tts_requests_per_call=4.0,
        tts_chars_per_line=400.0,
        reflection_enabled=True,
        acquiring_fee_pct=4.0,
        markirovka_rub_per_dial=0.30,
        outbound_answer_rate=0.25,
        inbound_rub_per_minute=0.50,
        platform_infra_rub_monthly=45_000.0,
        storage_rub_per_call_minute=0.05,
    )


@dataclass(frozen=True)
class CallShape:
    name: str
    duration_seconds: float
    caller_turns: int
    assistant_talk_fraction: float
    caller_chars_per_turn: int
    assistant_chars_per_turn: int
    outbound_mobile: bool
    operator_seconds: float = 0.0

    @property
    def ai_seconds(self) -> float:
        return self.duration_seconds - self.operator_seconds


# Three shapes, not one average — off-band cost is per-call and per-turn, so shape dominates ₽/min.
CALL_SHAPES: tuple[CallShape, ...] = (
    CallShape("Wrong number (45s)", 45.0, 2, 0.45, 60, 110, True),
    CallShape("Booking (3 min)", 180.0, 12, 0.45, 90, 180, True),
    CallShape("Complex (10 min)", 600.0, 35, 0.50, 110, 210, True),
    CallShape("Escalated (2 min AI + 3 min human)", 300.0, 8, 0.45, 90, 180, True, operator_seconds=180.0),
)


@dataclass(frozen=True)
class AgentSpec:
    label: str
    instruction_chars: int  # literal prompt text measured in src/ai/agents/*.py
    schema_chars: int  # pydantic-ai forces the output schema into every request
    fixed_extra_chars: int  # user-prompt boilerplate
    transcript_turns: int  # 0 = whole transcript
    includes_system_prompt: bool  # post_call_agent's user prompt carries the live assistant prompt verbatim
    output_tokens_base: int
    output_tokens_per_caller_turn: float


CONTROL_AGENT = AgentSpec("Control plane (route/end/escalate)", 7_441, 1_598, 195, 12, False, 60, 0.0)
POST_CALL_AGENT = AgentSpec("Post-call analysis (sentiment+summary+outcome)", 5_077, 3_110, 120, 0, True, 280, 12.0)
FRAUD_AGENT = AgentSpec("Fraud detection", 2_551, 1_208, 95, 0, False, 60, 0.0)
REFLECTION_AGENT = AgentSpec("Self-learning reflection", 5_204, 1_809, 41, 0, False, 300, 0.0)


def tokens(chars: float, assume: Assumptions) -> float:
    return chars / assume.chars_per_token


def transcript_chars(shape: CallShape, turns: int) -> float:
    # A "turn" here is one caller utterance plus the assistant reply it triggers.
    per_turn = shape.caller_chars_per_turn + shape.assistant_chars_per_turn
    used = shape.caller_turns if turns == 0 else min(turns, shape.caller_turns)
    return used * per_turn


def agent_call_rub(spec: AgentSpec, shape: CallShape, assume: Assumptions) -> float:
    prompt_chars = spec.instruction_chars + spec.schema_chars + spec.fixed_extra_chars
    prompt_chars += transcript_chars(shape, spec.transcript_turns)
    if spec.includes_system_prompt:
        prompt_chars += assume.system_prompt_chars
    out = spec.output_tokens_base + spec.output_tokens_per_caller_turn * shape.caller_turns
    return price_usage(
        DEFAULT_AGENT_MODEL,
        {Unit.INPUT_TEXT_TOKEN: tokens(prompt_chars, assume), Unit.OUTPUT_TEXT_TOKEN: out},
    )


def realtime_text_rub(shape: CallShape, assume: Assumptions) -> float:
    # Each turn re-sends system prompt + full history + the new caller line; the prefix is cache-eligible.
    turns = max(1, shape.caller_turns)
    system = tokens(assume.system_prompt_chars, assume)
    caller = tokens(shape.caller_chars_per_turn, assume)
    assistant = tokens(shape.assistant_chars_per_turn, assume)
    history = (caller + assistant) * turns * (turns - 1) / 2
    fresh = system + turns * caller
    cached = system * (turns - 1) + history
    if not assume.prompt_cache_works:
        fresh, cached = fresh + cached, 0.0
    return price_usage(
        CONFIG.REALTIME_MODEL,
        {
            Unit.INPUT_TEXT_TOKEN: fresh,
            Unit.CACHED_INPUT_TEXT_TOKEN: cached,
            Unit.OUTPUT_TEXT_TOKEN: turns * assistant,
        },
    )


def telephony_rub(shape: CallShape, assume: Assumptions) -> float:
    if shape.outbound_mobile:
        # The production rate table, called exactly as the reconciler calls it (per-minute, ceiling).
        return exolve_call_cost_rub(MOBILE_SAMPLE_NUMBER, int(shape.duration_seconds))
    return (shape.duration_seconds / 60.0) * assume.inbound_rub_per_minute


@dataclass(frozen=True)
class CallCost:
    shape: CallShape
    audio_in: float
    audio_out: float
    realtime_text: float
    control_plane: float
    post_call: float
    speechkit_tts: float
    telephony: float
    storage: float
    markirovka: float
    transcription: float = 0.0

    def components(self) -> tuple[tuple[str, float], ...]:
        return (
            ("Post-transfer transcription (2 legs)", self.transcription),
            ("Realtime audio in (whole call)", self.audio_in),
            ("Realtime audio out (assistant)", self.audio_out),
            ("Realtime text tokens", self.realtime_text),
            ("Control-plane classifier", self.control_plane),
            ("Post-call agents", self.post_call),
            ("SpeechKit TTS", self.speechkit_tts),
            ("Telephony (Exolve)", self.telephony),
            ("Маркировка (÷ answer rate)", self.markirovka),
            ("Recording storage", self.storage),
        )

    def total(self) -> float:
        return sum(value for _, value in self.components())

    def per_minute(self) -> float:
        return self.total() / (self.shape.duration_seconds / 60.0)


def compute_call_cost(shape: CallShape, assume: Assumptions) -> CallCost:
    # add_input_audio (call.py:358) meters EVERY frame we forward — silence and assistant speech included.
    audio_in = shape.ai_seconds * registry_rate(CONFIG.REALTIME_MODEL, Unit.INPUT_AUDIO_SECOND)
    spoken = shape.ai_seconds * shape.assistant_talk_fraction * (1 + assume.barge_in_waste_fraction)
    audio_out = spoken * registry_rate(CONFIG.REALTIME_MODEL, Unit.OUTPUT_AUDIO_SECOND)

    control_runs = shape.caller_turns * assume.control_runs_per_caller_turn
    control = control_runs * agent_call_rub(CONTROL_AGENT, shape, assume)

    post = agent_call_rub(POST_CALL_AGENT, shape, assume)
    post += agent_call_rub(FRAUD_AGENT, shape, assume)
    if assume.reflection_enabled:
        post += agent_call_rub(REFLECTION_AGENT, shape, assume)

    units_per_line = math.ceil(assume.tts_chars_per_line / SPEECHKIT_CHARS_PER_UNIT)
    tts = assume.tts_requests_per_call * units_per_line * SPEECHKIT_RUB_PER_REQUEST

    blocks = math.ceil(shape.operator_seconds / STT_BLOCK_SECONDS) if shape.operator_seconds else 0
    transcription = (
        blocks
        * STT_BLOCK_SECONDS
        * TRANSCRIBED_LEGS_PER_CALL
        * registry_rate(STREAMING_STT_MODEL, Unit.INPUT_AUDIO_SECOND)
    )

    return CallCost(
        shape=shape,
        audio_in=audio_in,
        audio_out=audio_out,
        realtime_text=realtime_text_rub(shape, assume),
        control_plane=control,
        post_call=post,
        speechkit_tts=tts,
        telephony=telephony_rub(shape, assume),
        storage=(shape.duration_seconds / 60.0) * assume.storage_rub_per_call_minute,
        markirovka=(assume.markirovka_rub_per_dial / assume.outbound_answer_rate if shape.outbound_mobile else 0.0),
        transcription=transcription,
    )


@dataclass(frozen=True)
class PlanMonth:
    plan_name: str
    included_minutes: int
    minutes_used: float
    calls: float
    subscription_rub: float
    overage_rub: float
    acquiring_rub: float
    variable_rub: float
    fixed_rub: float

    def revenue(self) -> float:
        return self.subscription_rub + self.overage_rub

    def gross_profit(self) -> float:
        return self.revenue() - self.acquiring_rub - self.variable_rub - self.fixed_rub

    def gross_margin_pct(self) -> float:
        return 100.0 * self.gross_profit() / self.revenue() if self.revenue() else 0.0


def fixed_monthly_rub(assume: Assumptions, customers: int) -> float:
    return (LIVEKIT_VM_RUB_MONTHLY + assume.platform_infra_rub_monthly) / max(1, customers)


def compute_plan_month(
    plan: PlanSpec,
    shape: CallShape,
    assume: Assumptions,
    minutes: float,
    customers: int,
) -> PlanMonth:
    cost = compute_call_cost(shape, assume)
    duration_min = shape.duration_seconds / 60.0
    calls = minutes / duration_min
    subscription = plan.monthly_price / 100.0
    overage = max(0.0, minutes - plan.included_minutes) * (plan.price_per_extra_minute / 100.0)
    revenue = subscription + overage
    return PlanMonth(
        plan_name=plan.name,
        included_minutes=plan.included_minutes,
        minutes_used=minutes,
        calls=calls,
        subscription_rub=subscription,
        overage_rub=overage,
        acquiring_rub=revenue * assume.acquiring_fee_pct / 100.0,
        variable_rub=calls * cost.total(),
        fixed_rub=fixed_monthly_rub(assume, customers),
    )


def breakeven_minutes(plan: PlanSpec, shape: CallShape, assume: Assumptions, customers: int) -> float:
    # Minutes at which this plan stops making money. Negative = it never does within the modelled regime.
    cost_per_min = compute_call_cost(shape, assume).per_minute()
    keep = 1.0 - assume.acquiring_fee_pct / 100.0
    fixed = fixed_monthly_rub(assume, customers)
    at_zero = plan.monthly_price / 100.0 * keep - fixed
    at_ceiling = at_zero - plan.included_minutes * cost_per_min
    marginal = plan.price_per_extra_minute / 100.0 * keep - cost_per_min
    if at_zero <= 0:
        return 0.0  # the subscription cannot even carry its share of fixed cost
    if at_ceiling < 0:
        return at_zero / cost_per_min
    if marginal >= 0:
        return -1.0  # profitable through the bundle and on every overage minute
    return plan.included_minutes + at_ceiling / -marginal


def rub(amount: float) -> str:
    return f"{amount:,.2f}".replace(",", " ") + " ₽"


def active_plans() -> tuple[PlanSpec, ...]:
    return tuple(p for p in PLAN_CATALOG if p.is_active)


def print_rates() -> None:
    print("\n=== Verified rates (vendor price page read today; RUB incl. VAT) ===\n")
    for rate in VERIFIED_RATES:
        print(f"  {rate.label:34s} {rate.value:>10.4f} {rate.unit:<12s}")
        print(f"  {'':34s} {rate.source}")
    print(
        "\n  VAT: «Все цены в рублях и тенге указаны с НДС» — "
        f"{YANDEX_PRICING_URL}; Exolve tables say «с учётом НДС».\n"
        "  We invoice Без НДС (УСН), so input VAT is not reclaimable — these gross prices are the cash cost.\n"
        "  RU standard VAT rose 20% → 22% on 2026-01-01 (ФЗ 425-ФЗ); vendor gross prices already reflect it."
    )


def print_founder_inputs(assume: Assumptions) -> None:
    print("\n=== UNVERIFIED inputs — founder must confirm before this goes in a deck ===\n")
    rows = (
        ("chars per Yandex token (RU)", f"{assume.chars_per_token}", "free to pin: TokenizerService не тарифицируется"),
        ("assistant system prompt chars", f"{assume.system_prompt_chars}", "7 844 static in prompt_assembler + owner"),
        (
            "control runs / caller turn",
            f"{assume.control_runs_per_caller_turn}",
            "MEASURED prod 2026-08-16: 1.12 recorded/turn (n=11 calls, 5.09 turns avg)",
        ),
        ("Yandex prompt cache works", f"{assume.prompt_cache_works}", "«Кеширование … не гарантируется»"),
        ("barge-in wasted output audio", f"{assume.barge_in_waste_fraction}", "metered before the discard check"),
        ("SpeechKit lines / call", f"{assume.tts_requests_per_call}", "NOT recorded by CostService at all"),
        ("SpeechKit chars / line", f"{assume.tts_chars_per_line}", "TTS v3 bills 1 unit per 250 chars"),
        (
            "acquiring fee %",
            f"{assume.acquiring_fee_pct}",
            "CP has no rate card — read the LK contract; wire/СБП B2B ≈ 0, blend scales with card share",
        ),
        ("маркировка ₽/dial", f"{assume.markirovka_rub_per_dial}", "billed per ATTEMPT — unanswered dials included"),
        ("outbound answer rate", f"{assume.outbound_answer_rate}", "divides the dial fee into per-connected-call cost"),
        ("fiscalization ₽/чек", "n/a", "Cloud Чеки fee unknown until enabled in the CP cabinet — NOT modelled"),
        ("inbound ₽/min", f"{assume.inbound_rub_per_minute}", "Exolve publishes only 8-800 (3,05 ₽/мин)"),
        ("platform infra ₽/month", f"{assume.platform_infra_rub_monthly}", "k8s + PG + Valkey + S3 + LB + obs"),
        ("recording storage ₽/call-min", f"{assume.storage_rub_per_call_minute}", "purge job unimplemented"),
    )
    for label, value, note in rows:
        print(f"  {label:32s} {value:>10s}   {note}")
    print(
        "\n  Infra spec awaiting a price: Timeweb Managed K8s control plane; node pool 2×(2 vCPU/8 GB);\n"
        "  observability node 2 vCPU/4 GB + 10 GiB PVC; Load Balancer; Container Registry; managed\n"
        "  PostgreSQL; managed Valkey; two S3 buckets. Only the LiveKit VM (1 062 ₽/мес) is priced."
    )


def print_call_costs(assume: Assumptions) -> None:
    print("\n=== Per-call cost by shape (central assumptions) ===\n")
    header = f"  {'Component':34s}" + "".join(f"{s.name:>22s}" for s in CALL_SHAPES)
    print(header)
    print("  " + "-" * (len(header) - 2))
    costs = [compute_call_cost(s, assume) for s in CALL_SHAPES]
    labels = [label for label, _ in costs[0].components()]
    for index, label in enumerate(labels):
        line = f"  {label:34s}"
        for cost in costs:
            value = cost.components()[index][1]
            line += f"{rub(value):>16s}{100 * value / cost.total():>6.0f}%"
        print(line)
    total_line = f"  {'TOTAL':34s}"
    minute_line = f"  {'  → per minute':34s}"
    turns_line = f"  {'  → caller turns':34s}"
    for cost in costs:
        total_line += f"{rub(cost.total()):>16s}{'':>6s}"
        minute_line += f"{rub(cost.per_minute()):>16s}{'':>6s}"
        turns_line += f"{cost.shape.caller_turns:>16d}{'':>6s}"
    print("  " + "-" * (len(header) - 2))
    print(total_line)
    print(minute_line)
    print(turns_line)


def print_cost_band() -> None:
    print("\n=== Per-call cost range (optimistic ↔ pessimistic on the unverified inputs) ===\n")
    print(f"  {'Shape':22s}{'Optimistic':>14s}{'Central':>14s}{'Pessimistic':>14s}{'₽/min range':>24s}")
    print("  " + "-" * 86)
    for shape in CALL_SHAPES:
        low = compute_call_cost(shape, optimistic_assumptions())
        mid = compute_call_cost(shape, central_assumptions())
        high = compute_call_cost(shape, pessimistic_assumptions())
        band = f"{low.per_minute():.2f} – {high.per_minute():.2f} ₽"
        print(f"  {shape.name:22s}{rub(low.total()):>14s}{rub(mid.total()):>14s}{rub(high.total()):>14s}{band:>24s}")


def print_plan_table(shape: CallShape, absorption: float, customers: int) -> None:
    print(
        f"\n=== Monthly economics per customer — {shape.name}, "
        f"{absorption:.0f}% of bundle used, fixed cost split {customers} ways ===\n"
    )
    header = (
        f"  {'Plan':8s}{'Incl.':>8s}{'Used':>9s}{'Calls':>8s}{'Revenue':>13s}"
        f"{'Acquiring':>12s}{'Variable':>13s}{'Fixed':>11s}{'Gross':>13s}{'Margin band':>20s}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for plan in active_plans():
        minutes = plan.included_minutes * absorption / 100.0
        mid = compute_plan_month(plan, shape, central_assumptions(), minutes, customers)
        low = compute_plan_month(plan, shape, pessimistic_assumptions(), minutes, customers)
        high = compute_plan_month(plan, shape, optimistic_assumptions(), minutes, customers)
        band = f"{low.gross_margin_pct():.0f}% – {high.gross_margin_pct():.0f}%"
        print(
            f"  {plan.name:8s}{plan.included_minutes:>8,d}{minutes:>9,.0f}{mid.calls:>8,.0f}"
            f"{rub(mid.revenue()):>13s}{rub(mid.acquiring_rub):>12s}{rub(mid.variable_rub):>13s}"
            f"{rub(mid.fixed_rub):>11s}{rub(mid.gross_profit()):>13s}{band:>20s}"
        )
    print("\n  Margin band = pessimistic ↔ optimistic inputs; the central column is the point estimate.")
    print("\n  Margins above are DIRECT-customer figures. Partner share is lifetime % of revenue, so a")
    print("  partner-attributed customer loses exactly that many points:")
    for plan in active_plans():
        minutes = plan.included_minutes * absorption / 100.0
        mid = compute_plan_month(plan, shape, central_assumptions(), minutes, customers)
        direct = mid.gross_margin_pct()
        tiers = " · ".join(f"{tier}%: {direct - tier:.0f}%" for tier in (10, 20, 30))
        print(f"    {plan.name:8s} direct {direct:.0f}%  →  {tiers}")


def print_breakeven(customers: int) -> None:
    print(f"\n=== Break-even minutes (plan starts losing money above this), fixed split {customers} ways ===\n")
    header = f"  {'Plan':8s}{'Included':>10s}" + "".join(f"{s.name:>22s}" for s in CALL_SHAPES)
    print(header)
    print("  " + "-" * (len(header) - 2))
    for plan in active_plans():
        line = f"  {plan.name:8s}{plan.included_minutes:>10,d}"
        for shape in CALL_SHAPES:
            value = breakeven_minutes(plan, shape, central_assumptions(), customers)
            line += f"{'never' if value < 0 else f'{value:,.0f} min':>22s}"
        print(line)
    print("\n  'never' = profitable through the bundle AND on every marginal overage minute.")


def print_fixed_sensitivity(shape: CallShape) -> None:
    print(f"\n=== Fixed-cost amortisation sensitivity — {shape.name} at 100% bundle use ===\n")
    counts = (10, 25, 50, 100, 250, 500)
    header = f"  {'Plan':8s}" + "".join(f"{f'{c} cust':>13s}" for c in counts)
    print(header)
    print("  " + "-" * (len(header) - 2))
    assume = central_assumptions()
    for plan in active_plans():
        line = f"  {plan.name:8s}"
        for count in counts:
            month = compute_plan_month(plan, shape, assume, float(plan.included_minutes), count)
            line += f"{month.gross_margin_pct():>12.1f}%"
        print(line)


def print_leaks() -> None:
    print("\n=== Cost paths the product does not bill or record ===\n")
    for line in (
        "Realtime tools     native file_search is resolved SERVER-SIDE: the realtime socket emits no tool-token field and no file_search_call event, so the 0.3 RUB/search is real cash we CANNOT observe — reconcile from Yandex billing, not from CostEvents",
        "Cancelled control  LATENT not active: measured 2026-08-16 on a real call, 23 dispatched / 0 superseded / 23 recorded (classifier ~800ms vs STT increments 3-30s apart). Fires only if the classifier ever slows past the STT cadence, and would be invisible in CostEvents by construction",
        "Playground         web_call.py:557 records cost with call_id=None and never debits the customer",
        "Partial debit      billing.py accepts min(balance, cost) and writes off the rest silently",
        "PHONE_NUMBER_RENTAL CostEvents carry the amount CHARGED to the customer, not what Exolve billed us",
    ):
        print(f"  {line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="alloya unit economics — per-call and per-customer, in RUB.")
    parser.add_argument("--absorption", type=float, default=100.0, help="%% of bundle minutes consumed")
    parser.add_argument("--customers", type=int, default=50, help="paying customers to amortise fixed cost over")
    parser.add_argument("--shape", type=int, default=1, help="call shape index for the monthly tables (0-2)")
    parser.add_argument("--rates-only", action="store_true", help="print rate provenance and exit")
    return parser


def main(argv: list[str] | None) -> int:
    args = build_parser().parse_args(argv)
    print_rates()
    if args.rates_only:
        return 0
    assume = central_assumptions()
    print_founder_inputs(assume)
    print_call_costs(assume)
    print_cost_band()
    shape = CALL_SHAPES[max(0, min(args.shape, len(CALL_SHAPES) - 1))]
    print_plan_table(shape, args.absorption, args.customers)
    print_plan_table(shape, 130.0, args.customers)
    print_breakeven(args.customers)
    print_fixed_sensitivity(shape)
    print_leaks()
    return 0


if __name__ == "__main__":
    sys.exit(main(None))
