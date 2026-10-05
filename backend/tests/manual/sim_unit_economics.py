import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, replace

from src.ai.models import (
    DEFAULT_AGENT_MODEL,
    MODEL_REGISTRY,
    POST_CALL_MODEL,
    STREAMING_STT_MODEL,
    SYNTHESIS_CHARS_PER_REQUEST,
    SYNTHESIS_MODEL,
    VOICE_ANSWER_MODEL,
    Unit,
    price_usage,
    stt_billed_seconds,
)
from src.enums.common import CurrencyEnum
from src.services.exolve_pricing import EXOLVE_MARKING_RUB_PER_ATTEMPT, EXOLVE_MARKING_TARIFF_URL, exolve_call_cost_rub
from src.services.plan_catalog import PLAN_CATALOG, PlanSpec


def assert_rub_only() -> None:
    for model in (
        DEFAULT_AGENT_MODEL,
        POST_CALL_MODEL,
        VOICE_ANSWER_MODEL,
        STREAMING_STT_MODEL,
        SYNTHESIS_MODEL,
    ):
        if MODEL_REGISTRY[model].currency is not CurrencyEnum.RUB:
            raise RuntimeError(f"{model} is not RUB-priced; this simulator's no-FX invariant no longer holds")


assert_rub_only()

YANDEX_PRICING_URL = "https://aistudio.yandex.ru/docs/ru/ai-studio/pricing"
SPEECHKIT_PRICING_URL = "https://aistudio.yandex.ru/docs/ru/speechkit/pricing"
EXOLVE_VOICE_URL = "https://community.exolve.ru/tariffs/api/voice/"
EXOLVE_NUMBERS_URL = "https://community.exolve.ru/tariffs/api/phones/"
EXOLVE_VOIP_TARIFF_URL = "https://community.exolve.ru/uploads/VOIP_Exolve_01_01_2026_ea93fe2f76.pdf"
TIMEWEB_SERVERS_URL = "https://timeweb.cloud/services/cloud-servers"
RATE_CHECKED_ON = "2026-10-05"

MOBILE_SAMPLE_NUMBER = "+79001234567"
MOSCOW_SAMPLE_NUMBER = "+74951234567"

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


PRICING_INPUTS: tuple[Rate, ...] = (
    Rate(
        "Streaming STT (per leg)",
        registry_rate(STREAMING_STT_MODEL, Unit.INPUT_AUDIO_SECOND),
        "₽/sec",
        f"{SPEECHKIT_PRICING_URL} — «Потоковое распознавание 0,1626 ₽» за 15 секунд ОДНОКАНАЛЬНОГО аудио; "
        "streaming bills «по правилам тарификации синхронного распознавания»",
    ),
    Rate(
        "Native generation input text",
        registry_rate(VOICE_ANSWER_MODEL, Unit.INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — {MODEL_REGISTRY[VOICE_ANSWER_MODEL].display_name}, MODEL_REGISTRY",
    ),
    Rate(
        "Native generation cached input text",
        registry_rate(VOICE_ANSWER_MODEL, Unit.CACHED_INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — {MODEL_REGISTRY[VOICE_ANSWER_MODEL].display_name}, MODEL_REGISTRY",
    ),
    Rate(
        "Native generation output text",
        registry_rate(VOICE_ANSWER_MODEL, Unit.OUTPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — {MODEL_REGISTRY[VOICE_ANSWER_MODEL].display_name}, MODEL_REGISTRY",
    ),
    Rate(
        "Control agent input text",
        registry_rate(DEFAULT_AGENT_MODEL, Unit.INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Alice AI LLM Flash, 0,1 ₽ / 1000 вх. токенов",
    ),
    Rate(
        "Control agent output text",
        registry_rate(DEFAULT_AGENT_MODEL, Unit.OUTPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — Alice AI LLM Flash, 0,2 ₽ / 1000 исх. токенов",
    ),
    Rate(
        "Post-call input text",
        registry_rate(POST_CALL_MODEL, Unit.INPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — {MODEL_REGISTRY[POST_CALL_MODEL].display_name}, MODEL_REGISTRY",
    ),
    Rate(
        "Post-call output text",
        registry_rate(POST_CALL_MODEL, Unit.OUTPUT_TEXT_TOKEN),
        "₽/token",
        f"{YANDEX_PRICING_URL} — {MODEL_REGISTRY[POST_CALL_MODEL].display_name}, MODEL_REGISTRY",
    ),
    Rate(
        "file_search request",
        registry_rate(VOICE_ANSWER_MODEL, Unit.FILE_SEARCH_REQUEST),
        "₽/request",
        f"{YANDEX_PRICING_URL} — «Инструмент поиска по файлам 300 ₽ / 1000 запросов»",
    ),
    Rate(
        "SpeechKit LiveTTS v3",
        registry_rate(SYNTHESIS_MODEL, Unit.SYNTHESIS_REQUEST),
        "₽/250 chars",
        f"{SPEECHKIT_PRICING_URL} — livetts API v3, MODEL_REGISTRY",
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
        "Exolve marking (published mobile maximum)",
        EXOLVE_MARKING_RUB_PER_ATTEMPT,
        "₽/initiated call",
        EXOLVE_MARKING_TARIFF_URL,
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
        "Exolve inbound to 8-800/8-804",
        3.05,
        "₽/min",
        f"{EXOLVE_VOICE_URL} — «Входящие вызовы на номера 8-800 … 3,05 ₽ с учётом НДС». "
        "The separate 8-804 rate is also 3,05 ₽; neither establishes a standard DID inbound tariff.",
    ),
    Rate(
        "LiveKit media-edge VM",
        LIVEKIT_VM_RUB_MONTHLY,
        "₽/month",
        f"{TIMEWEB_SERVERS_URL} — historical 1 062 ₽/month budget, not a current verified quote",
    ),
)


@dataclass(frozen=True)
class Assumptions:
    chars_per_token: float

    system_prompt_chars: int

    generation_extra_chars: int

    generation_output_overhead_tokens: int

    extra_generations_per_caller_turn: float

    team_routes_per_caller_turn: float

    callback_extractions_per_call: float

    end_checks_per_call: float

    prompt_cache_works: bool

    recognition_tail_seconds: float

    interrupted_replies_per_call: float

    interruption_audio_seconds: float

    tts_requests_per_call: float

    tts_chars_per_line: float

    reflections_per_call: float

    reflection_context_chars: int

    dedup_checks_per_reflection: float

    acquiring_fee_pct: float

    markirovka_rub_per_dial: float

    outbound_answer_rate: float

    inbound_rub_per_minute: float | None

    outbound_rub_per_minute: float | None

    kb_searches_per_caller_turn: float

    evidence_chars_per_caller_turn: int

    partner_pct: float

    partner_bonus_pct: float

    rub_to_currency: float

    number_cost_rub_monthly: float

    number_revenue_monthly: float

    platform_infra_rub_monthly: float

    storage_rub_per_call_minute: float


def central_assumptions() -> Assumptions:
    return Assumptions(
        chars_per_token=3.4,
        system_prompt_chars=12_000,
        generation_extra_chars=2_000,
        generation_output_overhead_tokens=40,
        extra_generations_per_caller_turn=0.10,
        team_routes_per_caller_turn=0.0,
        callback_extractions_per_call=0.0,
        end_checks_per_call=1.0,
        prompt_cache_works=False,
        recognition_tail_seconds=0.9,
        interrupted_replies_per_call=0.5,
        interruption_audio_seconds=8.0,
        tts_requests_per_call=2.0,
        tts_chars_per_line=180.0,
        reflections_per_call=0.0,
        reflection_context_chars=12_000,
        dedup_checks_per_reflection=1.0,
        acquiring_fee_pct=3.0,
        markirovka_rub_per_dial=EXOLVE_MARKING_RUB_PER_ATTEMPT,
        outbound_answer_rate=0.40,
        inbound_rub_per_minute=None,
        outbound_rub_per_minute=exolve_call_cost_rub(MOBILE_SAMPLE_NUMBER, 60),
        kb_searches_per_caller_turn=0.5,
        evidence_chars_per_caller_turn=1_000,
        partner_pct=0.0,
        partner_bonus_pct=0.0,
        rub_to_currency=1.0,
        number_cost_rub_monthly=210.0,
        number_revenue_monthly=210.0,
        platform_infra_rub_monthly=30_000.0,
        storage_rub_per_call_minute=0.02,
    )


def optimistic_assumptions(assume: Assumptions) -> Assumptions:
    return replace(
        assume,
        chars_per_token=4.0,
        system_prompt_chars=9_000,
        extra_generations_per_caller_turn=0.0,
        prompt_cache_works=True,
        interrupted_replies_per_call=0.0,
        tts_requests_per_call=1.0,
        tts_chars_per_line=120.0,
        platform_infra_rub_monthly=20_000.0,
        storage_rub_per_call_minute=0.01,
    )


def pessimistic_assumptions(assume: Assumptions) -> Assumptions:
    return replace(
        assume,
        chars_per_token=2.8,
        system_prompt_chars=16_000,
        extra_generations_per_caller_turn=0.5,
        prompt_cache_works=False,
        interrupted_replies_per_call=2.0,
        tts_requests_per_call=4.0,
        tts_chars_per_line=400.0,
        platform_infra_rub_monthly=45_000.0,
        storage_rub_per_call_minute=0.05,
    )


@dataclass(frozen=True)
class CallShape:
    name: str
    duration_seconds: float
    caller_turns: int
    caller_audio_fraction: float
    caller_chars_per_turn: int
    assistant_chars_per_turn: int
    outbound_mobile: bool
    operator_seconds: float

    @property
    def ai_seconds(self) -> float:
        return self.duration_seconds - self.operator_seconds


CALL_SHAPES: tuple[CallShape, ...] = (
    CallShape("Wrong number (45s)", 45.0, 2, 0.35, 60, 110, True, 0.0),
    CallShape("Booking (3 min)", 180.0, 12, 0.35, 90, 180, True, 0.0),
    CallShape("Complex (10 min)", 600.0, 35, 0.40, 110, 210, True, 0.0),
    CallShape("Escalated (2 min AI + 3 min human)", 300.0, 8, 0.35, 90, 180, True, 180.0),
)


@dataclass(frozen=True)
class AgentSpec:
    label: str
    model: str
    instruction_chars: int
    schema_chars: int
    fixed_extra_chars: int
    transcript_turns: int
    includes_system_prompt: bool
    output_tokens_base: int
    output_tokens_per_caller_turn: float


TEAM_AGENT = AgentSpec(
    "Team selection",
    DEFAULT_AGENT_MODEL,
    1_600,
    300,
    1_000,
    12,
    False,
    20,
    0.0,
)
CALLBACK_AGENT = AgentSpec("Callback extraction", DEFAULT_AGENT_MODEL, 6_000, 3_000, 500, 0, False, 120, 0.0)
END_AGENT = AgentSpec("Caller-ending check", DEFAULT_AGENT_MODEL, 1_100, 300, 100, 0, False, 20, 0.0)
POST_CALL_AGENT = AgentSpec(
    "Post-call analysis (sentiment+summary+outcome)",
    POST_CALL_MODEL,
    7_017,
    4_034,
    120,
    0,
    True,
    280,
    12.0,
)
FRAUD_AGENT = AgentSpec(
    "Fraud detection",
    DEFAULT_AGENT_MODEL,
    2_551,
    1_208,
    95,
    0,
    False,
    60,
    0.0,
)
REFLECTION_AGENT = AgentSpec(
    "Self-learning reflection",
    DEFAULT_AGENT_MODEL,
    5_204,
    1_809,
    41,
    0,
    False,
    300,
    0.0,
)
DEDUP_AGENT = AgentSpec("Learning deduplication", DEFAULT_AGENT_MODEL, 1_500, 500, 3_000, 0, False, 20, 0.0)


def tokens(chars: float, assume: Assumptions) -> float:
    return chars / assume.chars_per_token


def transcript_chars(shape: CallShape, turns: int) -> float:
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
        spec.model,
        {
            Unit.INPUT_TEXT_TOKEN: tokens(prompt_chars, assume),
            Unit.OUTPUT_TEXT_TOKEN: out,
        },
    )


def generation_rub(shape: CallShape, assume: Assumptions) -> float:
    system = tokens(assume.system_prompt_chars + assume.generation_extra_chars, assume)
    caller = tokens(shape.caller_chars_per_turn, assume)
    assistant = tokens(shape.assistant_chars_per_turn, assume)
    evidence = tokens(assume.evidence_chars_per_caller_turn, assume)
    fresh, cached = system, 0.0
    output = assistant + assume.generation_output_overhead_tokens
    for turn in range(shape.caller_turns):
        prefix = system + assistant + turn * (caller + assistant)
        repeats = 1 + assume.extra_generations_per_caller_turn
        fresh += repeats * (caller + evidence + (0 if assume.prompt_cache_works else prefix))
        cached += repeats * prefix if assume.prompt_cache_works else 0
        output += repeats * (assistant + assume.generation_output_overhead_tokens)
    return price_usage(
        VOICE_ANSWER_MODEL,
        {
            Unit.INPUT_TEXT_TOKEN: fresh,
            Unit.CACHED_INPUT_TEXT_TOKEN: cached,
            Unit.OUTPUT_TEXT_TOKEN: output,
        },
    )


def telephony_rub(shape: CallShape, assume: Assumptions) -> float | None:
    rate = assume.outbound_rub_per_minute if shape.outbound_mobile else assume.inbound_rub_per_minute
    if rate is None or (shape.operator_seconds > 0 and assume.outbound_rub_per_minute is None):
        return None
    caller = math.ceil(shape.duration_seconds / 60.0) * rate
    operator = (
        math.ceil(shape.operator_seconds / 60.0) * assume.outbound_rub_per_minute if shape.operator_seconds else 0
    )
    return caller + operator


@dataclass(frozen=True)
class CallCost:
    shape: CallShape
    caller_stt: float
    generation: float
    control_plane: float
    post_call: float
    speechkit_tts: float
    telephony: float | None
    storage: float
    markirovka: float
    knowledge: float
    interruption_stt: float
    transfer_stt: float

    def components(self) -> tuple[tuple[str, float | None], ...]:
        return (
            ("Caller streaming STT (per submitted utterance)", self.caller_stt),
            ("Native generation (opening + turns + extra requests)", self.generation),
            ("Conditional team/callback/end agents", self.control_plane),
            ("Post-call agents", self.post_call),
            ("LiveTTS (replies + interrupted requests + platform lines)", self.speechkit_tts),
            ("Interruption-history STT", self.interruption_stt),
            ("Post-transfer STT (2 legs)", self.transfer_stt),
            ("Caller/operator carrier legs", self.telephony),
            ("Маркировка (÷ answer rate)", self.markirovka),
            ("KB search requests", self.knowledge),
            ("Recording storage", self.storage),
        )

    def known_subtotal(self) -> float:
        return sum(value for _, value in self.components() if value is not None)

    def total(self) -> float | None:
        return self.known_subtotal() if self.telephony is not None else None

    def per_minute(self) -> float | None:
        total = self.total()
        return total / (self.shape.duration_seconds / 60.0) if total is not None else None


def compute_call_cost(shape: CallShape, assume: Assumptions) -> CallCost:
    if not 0 < assume.outbound_answer_rate <= 1:
        raise ValueError("Answer rate must be in (0, 1]")
    if not 0 <= shape.operator_seconds <= shape.duration_seconds or shape.duration_seconds <= 0:
        raise ValueError("Call duration must be positive and cover its operator leg")
    if shape.caller_turns < 1 or not 0 < shape.caller_audio_fraction <= 1 or assume.chars_per_token <= 0:
        raise ValueError("Turns and token ratio must be positive; caller audio fraction in (0, 1]")
    if any(
        not math.isfinite(value) or value < 0
        for value in (*asdict(assume).values(), *asdict(shape).values())
        if isinstance(value, (int, float))
    ):
        raise ValueError("Scenario quantities must be finite and nonnegative")
    if shape.caller_chars_per_turn < 1 or shape.assistant_chars_per_turn < 1:
        raise ValueError("Speech sizes must be positive")
    submitted = shape.ai_seconds * shape.caller_audio_fraction / shape.caller_turns + assume.recognition_tail_seconds
    caller_stt = price_usage(
        STREAMING_STT_MODEL,
        {Unit.INPUT_AUDIO_SECOND: shape.caller_turns * stt_billed_seconds(submitted)},
    )

    control = shape.caller_turns * assume.team_routes_per_caller_turn * agent_call_rub(TEAM_AGENT, shape, assume)
    control += assume.callback_extractions_per_call * agent_call_rub(CALLBACK_AGENT, shape, assume)
    control += assume.end_checks_per_call * agent_call_rub(END_AGENT, shape, assume)

    post = agent_call_rub(POST_CALL_AGENT, shape, assume)
    post += agent_call_rub(FRAUD_AGENT, shape, assume)
    reflection = replace(REFLECTION_AGENT, fixed_extra_chars=assume.reflection_context_chars)
    post += assume.reflections_per_call * (
        agent_call_rub(reflection, shape, assume)
        + assume.dedup_checks_per_reflection * agent_call_rub(DEDUP_AGENT, shape, assume)
    )

    synthesis_units = (shape.caller_turns + 1 + assume.interrupted_replies_per_call) * math.ceil(
        shape.assistant_chars_per_turn / SYNTHESIS_CHARS_PER_REQUEST
    )
    synthesis_units += assume.tts_requests_per_call * max(
        1, math.ceil(assume.tts_chars_per_line / SYNTHESIS_CHARS_PER_REQUEST)
    )
    tts = price_usage(SYNTHESIS_MODEL, {Unit.SYNTHESIS_REQUEST: synthesis_units})
    interruption_stt = price_usage(
        STREAMING_STT_MODEL,
        {
            Unit.INPUT_AUDIO_SECOND: assume.interrupted_replies_per_call
            * stt_billed_seconds(assume.interruption_audio_seconds)
        },
    )
    transfer_stt = (
        price_usage(
            STREAMING_STT_MODEL,
            {Unit.INPUT_AUDIO_SECOND: TRANSCRIBED_LEGS_PER_CALL * stt_billed_seconds(shape.operator_seconds)},
        )
        if shape.operator_seconds
        else 0.0
    )

    return CallCost(
        shape=shape,
        caller_stt=caller_stt,
        generation=generation_rub(shape, assume),
        control_plane=control,
        post_call=post,
        speechkit_tts=tts,
        telephony=telephony_rub(shape, assume),
        storage=(shape.duration_seconds / 60.0) * assume.storage_rub_per_call_minute,
        markirovka=(assume.markirovka_rub_per_dial / assume.outbound_answer_rate if shape.outbound_mobile else 0.0)
        + (assume.markirovka_rub_per_dial if shape.operator_seconds else 0.0),
        knowledge=price_usage(
            VOICE_ANSWER_MODEL,
            {Unit.FILE_SEARCH_REQUEST: shape.caller_turns * assume.kb_searches_per_caller_turn},
        ),
        interruption_stt=interruption_stt,
        transfer_stt=transfer_stt,
    )


@dataclass(frozen=True)
class PlanMonth:
    plan_name: str
    currency: CurrencyEnum
    month_index: int
    minutes_used: float
    recognized_revenue: float
    cash_received: float
    acquiring: float
    acquiring_cash: float
    partner: float
    partner_cash: float
    variable: float | None
    known_variable: float
    fixed: float

    def contribution(self) -> float | None:
        if self.variable is None:
            return None
        return self.recognized_revenue - self.acquiring - self.partner - self.variable - self.fixed

    def margin_pct(self) -> float | None:
        contribution = self.contribution()
        return (
            100 * contribution / self.recognized_revenue
            if contribution is not None and self.recognized_revenue
            else None
        )

    def cash_after_costs(self) -> float | None:
        if self.variable is None:
            return None
        return self.cash_received - self.acquiring_cash - self.partner_cash - self.variable - self.fixed


def fixed_monthly_rub(assume: Assumptions, customers: int) -> float:
    if customers <= 0:
        raise ValueError("Customer count must be positive")
    return (LIVEKIT_VM_RUB_MONTHLY + assume.platform_infra_rub_monthly) / customers


def compute_plan_month(
    plan: PlanSpec,
    shape: CallShape,
    assume: Assumptions,
    minutes: float,
    customers: int,
    month_index: int,
) -> PlanMonth:
    if minutes < 0 or not 0 <= month_index < 12 or assume.rub_to_currency <= 0:
        raise ValueError("Invalid usage, month or reporting exchange rate")
    if plan.currency is CurrencyEnum.RUB and assume.rub_to_currency != 1:
        raise ValueError("A RUB tariff requires RUB costs; conversion must be one")
    if not 0 <= assume.partner_pct + assume.partner_bonus_pct <= 100 or not 0 <= assume.acquiring_fee_pct <= 100:
        raise ValueError("Invalid commercial percentages")
    cost = compute_call_cost(shape, assume)
    calls = minutes / (shape.duration_seconds / 60)
    subscription = plan.monthly_price / 100
    subscription_cash = subscription
    overage = max(0, minutes - plan.included_minutes) * plan.price_per_extra_minute / 100
    receipts = overage + assume.number_revenue_monthly
    rate_now = (assume.partner_pct + (assume.partner_bonus_pct if month_index < 3 else 0)) / 100
    subscription_partner = subscription * rate_now
    partner_cash = subscription_cash * rate_now + receipts * rate_now
    known_variable = calls * cost.known_subtotal() * assume.rub_to_currency
    known_variable += assume.number_cost_rub_monthly * assume.rub_to_currency
    return PlanMonth(
        plan_name=plan.name,
        currency=plan.currency,
        month_index=month_index,
        minutes_used=minutes,
        recognized_revenue=subscription + receipts,
        cash_received=subscription_cash + receipts,
        acquiring=(subscription + receipts) * assume.acquiring_fee_pct / 100,
        acquiring_cash=(subscription_cash + receipts) * assume.acquiring_fee_pct / 100,
        partner=subscription_partner + receipts * rate_now,
        partner_cash=partner_cash,
        variable=known_variable if cost.total() is not None else None,
        known_variable=known_variable,
        fixed=fixed_monthly_rub(assume, customers) * assume.rub_to_currency,
    )


@dataclass(frozen=True)
class UsageBreakpoints:
    first_loss_minutes: float | None
    recovery_minutes: float | None
    marginal_contribution_per_minute: float
    profitable_at_zero: bool


def usage_breakpoints(plan: PlanSpec, shape: CallShape, assume: Assumptions, customers: int) -> UsageBreakpoints | None:
    per_minute = compute_call_cost(shape, assume).per_minute()
    if per_minute is None:
        return None
    per_minute *= assume.rub_to_currency
    at_zero = compute_plan_month(plan, shape, assume, 0, customers, 0).contribution()
    at_bundle = at_zero - plan.included_minutes * per_minute
    keep = 1 - (assume.acquiring_fee_pct + assume.partner_pct + assume.partner_bonus_pct) / 100
    marginal = plan.price_per_extra_minute / 100 * keep - per_minute
    first_loss = None
    recovery = None
    if at_zero <= 0:
        first_loss = 0.0
    elif at_bundle < 0:
        first_loss = at_zero / per_minute
    elif marginal < 0:
        first_loss = plan.included_minutes + at_bundle / -marginal
    if at_bundle < 0 and marginal > 0:
        recovery = plan.included_minutes + -at_bundle / marginal
    return UsageBreakpoints(first_loss, recovery, marginal, at_zero > 0)


def active_plans() -> tuple[PlanSpec, ...]:
    return tuple(plan for plan in PLAN_CATALOG if plan.is_active)


def money(amount: float | None, currency: CurrencyEnum) -> str:
    return "UNKNOWN" if amount is None else f"{amount:,.2f} {currency.value}"


def print_rates() -> None:
    print(f"\n=== Pricing inputs; official Yandex/Exolve pages checked {RATE_CHECKED_ON} ===")
    for rate in PRICING_INPUTS:
        print(f"  {rate.label}: {rate.value:.6f} {rate.unit} — {rate.source}")
    print(
        "Registry prices are usage estimates, not reconciled invoices. Regional Yandex billing accounts can have "
        "their own price lists: RUB-to-local conversion models a shared RUB-billed account only. "
        "The VM price is a historical budget input, not a current supplier quote. "
        "Vendor gross prices are retained; no recoverable VAT or startup tax status is assumed."
    )


def print_inputs(assume: Assumptions) -> None:
    print(f"\n=== Native cascade: {STREAMING_STT_MODEL} → {VOICE_ANSWER_MODEL} → {SYNTHESIS_MODEL} ===")
    print("\n=== Scenario assumptions, not measured cohort facts ===")
    print(json.dumps(asdict(assume), ensure_ascii=False, indent=2))
    print("Agent payload estimates, not measured token usage:")
    print(
        json.dumps(
            [
                asdict(spec)
                for spec in (
                    TEAM_AGENT,
                    CALLBACK_AGENT,
                    END_AGENT,
                    POST_CALL_AGENT,
                    FRAUD_AGENT,
                    REFLECTION_AGENT,
                    DEDUP_AGENT,
                )
            ],
            ensure_ascii=False,
            indent=2,
        )
    )
    print(
        "Inbound standard-DID tariff is UNKNOWN unless supplied. Numeric inbound scenarios are hypotheses, not bounds "
        "on a provider invoice. Answer rate allocates the marking fee across connected calls; zero answers require "
        "the separate attempt-only budget below. The RU marking reference is the published mobile maximum 0.30 RUB; "
        "VympelCom is 0.2928. Explicit scenario rates override that reference; optional MAV/authorized-call charges "
        "may be additional. "
        "Carrier rounding and the outbound sub-3s exemption still need contract verification. "
        "One opening and one synthesized answer per caller turn are assumed. Each caller utterance has equal "
        "submitted audio duration (AI time × caller audio fraction ÷ turns, plus intake/endpoint tail), rounded "
        "individually to STT blocks. Real segment lengths/rotations, abandoned work and missing usage need telemetry. "
        "Extra generations cover tool continuations/retries; interrupted synthesis is charged on submitted text, "
        "not audible seconds. Interruption-history STT is separate. "
        "Solo calls have no team selection. Callback extraction, ending checks and eligible learning are explicit. "
        "Generation includes schema/state, growing heard history and evidence; no parallel KB answer or STS audio "
        "is priced. Cache reuse is hypothetical and excludes fresh caller/evidence tokens. "
        "Agent payloads/cadence, prompt sizes, KB rates, storage and infra are scenario inputs. "
        "A transfer includes a second carrier leg, two-leg STT and one connected-transfer marking estimate; "
        "failed transfer attempts are not observed."
    )


def print_calls(assume: Assumptions) -> None:
    print("\n=== Outbound shape estimates using RUB-equivalent vendor inputs ===")
    for shape in CALL_SHAPES:
        cost = compute_call_cost(shape, assume)
        print(
            f"  {shape.name}: {money(cost.total(), CurrencyEnum.RUB)}, per minute {money(cost.per_minute(), CurrencyEnum.RUB)}"
        )
        for label, value in cost.components():
            print(f"    {label}: {money(value, CurrencyEnum.RUB)}")
        low = compute_call_cost(shape, optimistic_assumptions(assume)).per_minute()
        high = compute_call_cost(shape, pessimistic_assumptions(assume)).per_minute()
        print(
            f"    AI/usage scenario band, not confidence interval: {money(low, CurrencyEnum.RUB)} to {money(high, CurrencyEnum.RUB)}/min"
        )


def print_plan_table(
    plans: tuple[PlanSpec, ...], shape: CallShape, assume: Assumptions, absorption: float, customers: int
) -> None:
    print(
        f"\n=== utilization {absorption:g}%, "
        f"partner {assume.partner_pct:g}% + initial {assume.partner_bonus_pct:g}pp, {customers} customers ==="
    )
    for plan in plans:
        month = compute_plan_month(plan, shape, assume, plan.included_minutes * absorption / 100, customers, 0)
        print(
            f"  {plan.name}: recognized {money(month.recognized_revenue, plan.currency)}, "
            f"cash received {money(month.cash_received, plan.currency)}, "
            f"provider cost {money(month.variable, plan.currency)}, payment fee {money(month.acquiring, plan.currency)}, "
            f"partner {money(month.partner, plan.currency)}, fixed {money(month.fixed, plan.currency)}, "
            f"contribution {money(month.contribution(), plan.currency)}"
        )
        if month.variable is None:
            print(f"    Known variable subtotal {money(month.known_variable, plan.currency)}; full margin suppressed")


def print_sensitivity(plans: tuple[PlanSpec, ...], shape: CallShape, assume: Assumptions, customers: int) -> None:
    print("\n=== Utilization / partner sensitivity ===")
    for share in (0, 10, 20, 30):
        scenario = replace(assume, partner_pct=share)
        for absorption in (25, 50, 100, 130):
            print_plan_table(plans, shape, scenario, absorption, customers)
    print("\n=== Answer-rate sensitivity, 1,000 original outbound attempts ===")
    outbound = replace(shape, outbound_mobile=True)
    for answer_rate in (0, 0.1, 0.25, 0.5, 1.0):
        marking = 1000 * assume.markirovka_rub_per_dial
        connected = 1000 * answer_rate
        per_connected = marking / connected if connected else None
        scenario = replace(assume, outbound_answer_rate=answer_rate or 1)
        cost = compute_call_cost(outbound, scenario)
        total = connected * cost.total() if cost.total() is not None else None
        if answer_rate == 0:
            total = marking
        print(
            f"  answer={answer_rate:.0%}: connected={connected:g}, marking={marking:.2f} RUB, "
            f"marking/connected={money(per_connected, CurrencyEnum.RUB)}, "
            f"known modeled attempt budget={money(total, CurrencyEnum.RUB)}"
        )
    print("\n=== Standard-DID inbound tariff hypotheses, first-month contribution ===")
    inbound = replace(shape, outbound_mobile=False)
    for rate in (None, 0, 0.5, 1.76, 3.05):
        for plan in plans:
            month = compute_plan_month(
                plan, inbound, replace(assume, inbound_rub_per_minute=rate), plan.included_minutes, customers, 0
            )
            print(f"  {plan.name} inbound={rate}: {money(month.contribution(), plan.currency)}")
    print("\n=== Fixed-cost amortization, selected scenario at full bundle ===")
    for count in (10, 25, 50, 100, 250):
        for plan in plans:
            month = compute_plan_month(plan, shape, assume, plan.included_minutes, count, 0)
            print(f"  {plan.name} customers={count}: {money(month.contribution(), plan.currency)}")


def print_breakpoints(plans: tuple[PlanSpec, ...], shape: CallShape, assume: Assumptions, customers: int) -> None:
    print("\n=== Usage breakpoints under the selected first-month scenario ===")
    for plan in plans:
        result = usage_breakpoints(plan, shape, assume, customers)
        print(f"  {plan.name}: {asdict(result) if result else 'UNKNOWN: carrier tariff missing'}")
    print("None means no crossing in this linear scenario, not unlimited real-world profitability.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline unit economics: estimates, coverage and cash/recognition, never customer pricing."
    )
    parser.add_argument("--absorption", type=float, default=100.0)
    parser.add_argument("--customers", type=int, default=50)
    parser.add_argument("--shape", type=int, choices=range(len(CALL_SHAPES)), default=1)
    parser.add_argument("--inbound", action="store_true")
    parser.add_argument("--team", action="store_true")
    parser.add_argument("--callback-extractions", type=float, default=0.0)
    parser.add_argument("--learning-share", type=float, default=0.0)
    parser.add_argument("--extra-generations-per-turn", type=float)
    parser.add_argument("--interruptions-per-call", type=float)
    parser.add_argument("--inbound-rub-per-minute", type=float)
    parser.add_argument("--outbound-rub-per-minute", type=float)
    parser.add_argument("--answer-rate", type=float, default=0.40)
    parser.add_argument("--marking-rub-per-attempt", type=float)
    parser.add_argument("--partner-pct", type=float, default=0)
    parser.add_argument("--partner-bonus-pct", type=float, default=0)
    parser.add_argument("--payment-fee-pct", type=float)
    parser.add_argument(
        "--currency",
        type=CurrencyEnum,
        choices=(CurrencyEnum.RUB, CurrencyEnum.BYN, CurrencyEnum.KZT),
        default=CurrencyEnum.RUB,
    )
    parser.add_argument("--rub-to-currency", type=float)
    parser.add_argument("--regional-plan", nargs=3, type=float, metavar=("MONTHLY", "MINUTES", "OVERAGE"))
    parser.add_argument("--number-cost-rub", type=float)
    parser.add_argument("--number-revenue", type=float)
    parser.add_argument("--rates-only", action="store_true")
    parser.add_argument("--sensitivity", action="store_true")
    return parser


def main(argv: list[str] | None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.absorption < 0 or args.customers <= 0 or not 0 < args.answer_rate <= 1:
        parser.error("Usage must be nonnegative; customers positive; answer rate in (0,1]")
    if any(
        value is not None and (not math.isfinite(value) or value < 0)
        for value in (
            args.absorption,
            args.rub_to_currency,
            args.partner_pct,
            args.partner_bonus_pct,
            args.payment_fee_pct,
            args.inbound_rub_per_minute,
            args.outbound_rub_per_minute,
            args.marking_rub_per_attempt,
            args.number_cost_rub,
            args.number_revenue,
            args.callback_extractions,
            args.learning_share,
            args.extra_generations_per_turn,
            args.interruptions_per_call,
        )
    ):
        parser.error("Rates and amounts must be finite and nonnegative")
    if args.learning_share > 1:
        parser.error("Eligible learning share must be in [0, 1]")
    if args.partner_pct + args.partner_bonus_pct > 100 or (
        args.payment_fee_pct is not None and args.payment_fee_pct > 100
    ):
        parser.error("Commercial percentages cannot exceed 100")
    if args.currency is not CurrencyEnum.RUB and any(
        value is None
        for value in (
            args.regional_plan,
            args.rub_to_currency,
            args.outbound_rub_per_minute,
            args.marking_rub_per_attempt,
            args.payment_fee_pct,
            args.number_cost_rub,
            args.number_revenue,
        )
    ):
        parser.error(
            "BYN/KZT require explicit --regional-plan, --rub-to-currency, --outbound-rub-per-minute, "
            "--marking-rub-per-attempt, --payment-fee-pct, --number-cost-rub and --number-revenue; no RU tariff reuse"
        )
    fx = args.rub_to_currency if args.rub_to_currency is not None else 1
    if fx <= 0 or (args.currency is CurrencyEnum.RUB and fx != 1):
        parser.error("Positive explicit conversion required; RUB conversion must equal one")
    plans = active_plans()
    if args.regional_plan is not None:
        monthly, minutes, overage = args.regional_plan
        if any(not math.isfinite(value) or value < 0 for value in args.regional_plan) or minutes != int(minutes):
            parser.error("Regional tariff amounts must be finite/nonnegative and minutes integral")
        plans = (
            replace(
                plans[0],
                name="Explicit scenario",
                currency=args.currency,
                monthly_price=round(monthly * 100),
                included_minutes=int(minutes),
                price_per_extra_minute=round(overage * 100),
            ),
        )
    baseline = central_assumptions()
    assume = replace(
        baseline,
        team_routes_per_caller_turn=1.0 if args.team else 0.0,
        callback_extractions_per_call=args.callback_extractions,
        reflections_per_call=args.learning_share,
        extra_generations_per_caller_turn=args.extra_generations_per_turn
        if args.extra_generations_per_turn is not None
        else baseline.extra_generations_per_caller_turn,
        interrupted_replies_per_call=args.interruptions_per_call
        if args.interruptions_per_call is not None
        else baseline.interrupted_replies_per_call,
        inbound_rub_per_minute=args.inbound_rub_per_minute,
        outbound_rub_per_minute=args.outbound_rub_per_minute
        if args.outbound_rub_per_minute is not None
        else baseline.outbound_rub_per_minute,
        outbound_answer_rate=args.answer_rate,
        markirovka_rub_per_dial=args.marking_rub_per_attempt
        if args.marking_rub_per_attempt is not None
        else baseline.markirovka_rub_per_dial,
        acquiring_fee_pct=args.payment_fee_pct if args.payment_fee_pct is not None else baseline.acquiring_fee_pct,
        partner_pct=args.partner_pct,
        partner_bonus_pct=args.partner_bonus_pct,
        rub_to_currency=fx,
        number_cost_rub_monthly=args.number_cost_rub
        if args.number_cost_rub is not None
        else baseline.number_cost_rub_monthly,
        number_revenue_monthly=args.number_revenue
        if args.number_revenue is not None
        else baseline.number_revenue_monthly,
    )
    print_rates()
    if args.rates_only:
        return 0
    print_inputs(assume)
    print_calls(assume)
    shape = replace(CALL_SHAPES[args.shape], outbound_mobile=not args.inbound)
    print_plan_table(plans, shape, assume, args.absorption, args.customers)
    print_breakpoints(plans, shape, assume, args.customers)
    if args.sensitivity:
        print_sensitivity(plans, shape, assume, args.customers)
    print(
        "\nDecision limits: these are contribution scenarios, NOT net profit, accounting statements or proof of product-market fit. "
        "Refund timing, fiscalization, taxes, pooled number inventory, setup, support, CAC and optional carrier services "
        "need actual cohort inputs. Partner terms are cash-based; monthly scenarios are not statutory accounting. "
        "Wallet topups are assumed to cover usage "
        "and rental in the same month, without carryover or payout lag. The initial bonus is approximated as 3 months; "
        "actual 90-day dates/refunds are owned by the billing services. Validate carrier and Yandex invoices, a fee/receipt "
        "round trip and measured customer utilization before changing the flat offer or presenting investor margins."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(None))
