# Unit-economics simulator for alloya voice/text agents.
#
# Forecasts per-call cost, gross margin and monthly P&L for various scenarios
# BEFORE telephony numbers are wired in production. Pulls Yandex rates from
# MODEL_REGISTRY (single source of truth) and uses explicit sourced placeholders
# for provider-billed dimensions (PSTN per-minute, DID rental).
#
# === Rate provenance (verify before strategic decisions) ===================
# LLM / realtime audio: src/ai/models.py:MODEL_REGISTRY
#   ↳ matches https://aistudio.yandex.ru/docs/ru/ai-studio/pricing.html (USD tab,
#     excl. VAT) — verified 2026-05-27.
# file_search: $2.459016 per 1000 requests, excl. VAT — same source.
# Vector Store storage: free ("Не тарифицируется") — same source.
# Telephony: RU = Exolve (МТС Exolve = АО «МТТ»), src/services/exolve_pricing.py.
#   Outbound RU mobile/landline ₽/min rates are derived from that module (÷ FX).
#   Inbound per-minute + DID monthly rental are NOT in the codebase for Exolve →
#   placeholders flagged below.
# USD/RUB FX: CONFIG.USD_TO_RUB (default 77.0). Override via --fx.
#
# === Cost-model invariants ===============================================
# 1. Every internal price is USD ex-VAT. Customer-facing RUB inputs are also
#    treated as ex-VAT unless --customer-vat-included is passed.
# 2. Per-call breakdown components sum exactly to total (asserted at runtime).
# 3. Token-density assumptions (tokens-per-second of speech, prompt size,
#    file_search calls per conversation) are explicit fields on CallShape.
#    Override via CLI. Defaults documented inline with their basis.
# 4. price_usage() from src.ai.models is the only pricing primitive — when
#    MODEL_REGISTRY changes (e.g. Yandex announces a price cut), this script
#    reflects it automatically.

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass

from src.ai.models import DEFAULT_AGENT_MODEL, DEFAULT_REALTIME_MODEL, MODEL_REGISTRY, Unit, price_usage
from src.enums.common import CurrencyEnum


def price_usd(model_id: str, units: dict[Unit, float]) -> float:
    # Registry rates are in the provider's billing currency; this simulator reports USD throughout.
    cost = price_usage(model_id, units)
    rub = MODEL_REGISTRY[model_id].currency is CurrencyEnum.RUB
    return cost / _EXOLVE_FX_USD_TO_RUB if rub else cost


from src.services.exolve_pricing import RU_LANDLINE_DEFAULT, RU_MOBILE

# Exolve RU outbound dial rates are ₽/min ex-VAT — convert to USD/min at the same FX
# the simulator uses elsewhere (CONFIG.USD_TO_RUB; mirrored here as the default base).
_EXOLVE_FX_USD_TO_RUB: float = float(os.environ.get("USD_TO_RUB", "77.0"))

# === Sourced external rates (lock these) ====================================

# file_search is priced in the registry like any other billable unit — don't restate it here.
FILE_SEARCH_RUB_PER_REQUEST: float = MODEL_REGISTRY[DEFAULT_AGENT_MODEL].rates[Unit.FILE_SEARCH_REQUEST]

# Russian VAT (НДС) rate. Applied only when --include-vat is set for display.
RU_VAT_RATE: float = 0.20

# === Tunable assumptions (per-scenario; defaults documented inline) =========


@dataclass(frozen=True)
class CallShape:
    """Per-call conversation shape — drives every variable cost."""

    # Wall-clock call duration in seconds. Median for B2B voice agents = 3-5 min.
    duration_seconds: float = 240.0

    # Fraction of duration where the assistant is speaking (rest = user speaking + silence).
    # Russian B2B customer-service: assistant ~40-55% of audio. 0.5 = balanced.
    assistant_talk_fraction: float = 0.5

    # System prompt + assistant config compiled into context each session.
    # Production assistants run ~1500-2500 prompt tokens after compression.
    system_prompt_tokens: int = 2000

    # Tokens per second of transcribed audio. Russian conversational speech
    # ≈ 130 wpm ≈ 2.2 words/sec. Yandex tokenizer ≈ 1-2 tokens/word for Russian.
    # 3.0 tokens/sec is a defensible middle estimate; override per scenario.
    tokens_per_audio_second: float = 3.0

    # Assistant responses (LLM invocations) per call. Realtime bills per turn —
    # each turn re-sends system_prompt + full history + new user input. Cache
    # discounts the prefix portion. 4-min B2B voice call ≈ 15 turns (16s/turn).
    turns_per_call: int = 15

    # Yandex realtime caches input text prefix. Within-call hit rate is fully
    # determined by turn structure (computed, not estimated). Cross-call cache
    # TTL is undocumented; conservatively assume cold start per call.
    cross_call_cache_warmed: bool = False

    # Avg file_search invocations per call. Pure-FAQ agents: 2-4. Outbound
    # sales: ~1. 1.5 = balanced. Free if KB is disabled.
    file_search_calls_per_conversation: float = 1.5

    # Post-call analysis (sentiment + outcome classification) runs once each
    # against the full transcript. Tokens scale with duration; numbers here
    # estimate a 4-min call. Sized at the call.py:handle_response_done path.
    analysis_input_tokens_per_call: int = 3000
    analysis_output_tokens_per_call: int = 250


@dataclass(frozen=True)
class ProviderRates:
    """External-provider telephony rates. RU primary = Exolve (МТС Exolve = АО «МТТ»).

    RU outbound mobile/landline defaults are DERIVED from the real billing rates in
    src/services/exolve_pricing.py (RU_MOBILE / RU_LANDLINE_DEFAULT ₽/min ex-VAT, ÷ FX).
    Inbound per-minute and DID monthly rental are NOT in the codebase for Exolve →
    clearly-flagged placeholders; verify against Exolve pricing before any strategic
    decision. Override via CLI.
    """

    # PLACEHOLDER — Exolve inbound per-minute is NOT in the codebase.
    # verify against Exolve (АО «МТТ») pricing. Do not treat as sourced.
    pstn_inbound_usd_per_minute: float = 0.003

    # Exolve — outbound to RU landline. Derived from exolve_pricing.RU_LANDLINE_DEFAULT
    # (1.80 ₽/min ex-VAT) ÷ FX. Per-code RU_LANDLINE_RATES vary; this is the default.
    pstn_outbound_landline_usd_per_minute: float = RU_LANDLINE_DEFAULT / _EXOLVE_FX_USD_TO_RUB

    # Exolve — outbound to RU mobile. Derived from exolve_pricing.RU_MOBILE
    # (1.76 ₽/min ex-VAT) ÷ FX.
    pstn_outbound_mobile_usd_per_minute: float = RU_MOBILE / _EXOLVE_FX_USD_TO_RUB

    # BYOC (customer SIP trunk ↔ self-hosted LiveKit SIP). Voice traffic only,
    # customer pays their own PSTN termination.
    sip_byoc_usd_per_minute: float = 0.004

    # PLACEHOLDER — Exolve DID monthly rental is NOT in the codebase.
    # verify against Exolve (АО «МТТ») pricing. Do not treat as sourced.
    did_monthly_usd: float = 4.90

    # SIP registration (for BYOC trunks).
    sip_registration_monthly_usd: float = 10.0


@dataclass(frozen=True)
class CallMix:
    """How a tenant's call volume splits across PSTN legs. Must sum to 1.0."""

    inbound: float = 0.50  # incoming PSTN to a leased DID
    outbound_landline: float = 0.10  # outbound to Russian fixed-line
    outbound_mobile: float = 0.40  # outbound to Russian mobile

    def __post_init__(self) -> None:
        total = self.inbound + self.outbound_landline + self.outbound_mobile
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"CallMix fractions must sum to 1.0, got {total}")

    def blended_usd_per_minute(self, rates: "ProviderRates") -> float:
        return (
            self.inbound * rates.pstn_inbound_usd_per_minute
            + self.outbound_landline * rates.pstn_outbound_landline_usd_per_minute
            + self.outbound_mobile * rates.pstn_outbound_mobile_usd_per_minute
        )


@dataclass(frozen=True)
class BundlePlan:
    """Subscription tier as sold publicly. Source of truth:
    frontend/src/lib/data/pricing.ts:PRICING_TIERS. Keep both in sync.

    All RUB prices are AS LISTED on the public page → treated as VAT-inclusive
    by default (Russian B2B convention). Yearly = exactly 10× monthly
    (≈17% effective annual discount, equivalent to 2 months free).
    """

    name: str
    monthly_price_rub: float
    yearly_price_rub: float
    included_minutes: int
    overage_rub_per_minute: float
    dids_rented: int = 1


@dataclass(frozen=True)
class TenantScenario:
    """Per-customer usage + billing terms, independent of which plan they bought."""

    # Actual minutes consumed in the month. May be < or > plan.included_minutes.
    monthly_minutes_consumed: float
    # True → customer prepaid the year; effective monthly = yearly_price / 12.
    annual_billing: bool = False
    # Public-page RUB prices include VAT; pass False if you've already stripped 20%.
    customer_price_vat_included: bool = True


# === Partner program (mirrors alloya.ru/partner-agreement v3.1) ============


@dataclass(frozen=True)
class PartnerTier:
    """Mirrors §4.1 of partner-agreement. Three tiers + a "direct" pseudo-tier
    for customers acquired without any partner attribution.

    The §4.5 startup bonus (+10pp on Консультант/Интегратор for the first 90
    days) is modelled via `startup_bonus_pp` and `startup_window_months`.
    §6.1.1 enforces a 20% gross margin floor — if a tenant's per-customer
    margin would fall below that, we flag a `MARGIN_FLOOR_BREACH` invariant.
    """

    name: str
    base_commission_pct: float  # 0.00 (direct), 0.20, 0.30, 0.50
    startup_bonus_pp: float = 0.0  # +10pp during onboarding window
    startup_window_months: int = 0  # 3 months per §4.5


# Industry-realistic defaults; partner-agreement §4.1 + §4.5.
PARTNER_TIERS: dict[str, PartnerTier] = {
    "direct": PartnerTier(name="Direct (no partner)", base_commission_pct=0.0),
    "consultant": PartnerTier(
        name="Консультант", base_commission_pct=0.20, startup_bonus_pp=0.10, startup_window_months=3
    ),
    "integrator": PartnerTier(
        name="Интегратор", base_commission_pct=0.30, startup_bonus_pp=0.10, startup_window_months=3
    ),
    "strategist": PartnerTier(name="Стратег", base_commission_pct=0.50, startup_bonus_pp=0.0, startup_window_months=0),
}

# §6.1.1 contractual floor.
MIN_GROSS_MARGIN_PCT: float = 20.0


# === Business-level costs (not in any single contract page; defaults are
#     industry-realistic for Russian SMB SaaS — override per scenario) =======


@dataclass(frozen=True)
class BusinessCosts:
    """Costs that don't scale linearly with one customer's minutes — they apply
    at the channel or fleet level. All in RUB ex-VAT.

    None of these defaults are sourced from external docs (unlike the LLM and
    Exolve telephony rates). They reflect typical Russian SMB SaaS economics in 2026.
    Override every one before drawing strategic conclusions.
    """

    # CAC amortized per acquired paying customer. Realistic Russian voice-AI SMB
    # acquisition via VK/Telegram ads + content = ~30-75k₽/paying customer.
    cac_rub_per_paying_customer: float = 50_000.0
    # Expected LTV in months — drives CAC amortization. Russian SMB churn rate
    # is high; assume 12-18 months avg paying lifetime.
    expected_ltv_months: float = 15.0

    # Per-customer support cost: tickets + onboarding + CSM time amortized over
    # customer base. Higher for high-touch tiers; here a flat average.
    support_rub_per_customer_per_month: float = 800.0

    # Payment processor fees. CloudPayments ~3% for card; SBP ~0.5%; invoicing
    # 0%. Default = weighted typical mix (mostly card + some invoice).
    payment_processor_pct: float = 2.0  # % of gross customer payment

    # Corporate tax. ИП on УСН: 6% on revenue, 15% on (revenue - expenses).
    # Лицензиар per agreement §16 is ИП — most likely УСН 6% if revenue-based.
    tax_pct: float = 6.0
    tax_on_profit: bool = False  # True = 15% on profit (УСН доходы-расходы)

    # Fleet-level fixed opex per month: R&D payroll, hosting, office, accounting.
    # Allocated across paying customers when computing per-customer P&L.
    fixed_opex_rub_monthly: float = 0.0  # leave 0 for per-customer view; set for fleet view


# === Cost primitives ========================================================


def _yandex_costs(shape: CallShape, model_id: str = DEFAULT_REALTIME_MODEL) -> dict:
    """Returns realtime + analysis + file_search USD costs + cache breakdown."""
    assistant_seconds = shape.duration_seconds * shape.assistant_talk_fraction
    user_seconds = shape.duration_seconds - assistant_seconds
    output_text_tokens = int(assistant_seconds * shape.tokens_per_audio_second)

    # Realtime bills per turn — each LLM invocation re-sends system_prompt + full
    # history + new user input. Cache discounts the prefix portion. Derivation:
    # turn t input = S + (t-1)·(Tu+Ta) + Tu, where Tu/Ta = avg user/assistant
    # tokens per turn. Sum across K turns yields fresh + cached split below.
    K = max(1, shape.turns_per_call)
    S = shape.system_prompt_tokens
    total_user_tokens = user_seconds * shape.tokens_per_audio_second
    total_assistant_tokens = assistant_seconds * shape.tokens_per_audio_second
    Tu = total_user_tokens / K
    Ta = total_assistant_tokens / K

    # Turn 1 input (S + Tu) is fresh unless the cache is warm across calls.
    fresh_first_turn = Tu if shape.cross_call_cache_warmed else (S + Tu)
    cached_first_turn = S if shape.cross_call_cache_warmed else 0
    # Turns 2..K: fresh = current user input only; cached = system + history.
    fresh_later_turns = (K - 1) * Tu
    cached_later_turns = (K - 1) * S + (Tu + Ta) * K * (K - 1) / 2

    fresh_input_tokens = fresh_first_turn + fresh_later_turns
    cached_input_tokens = cached_first_turn + cached_later_turns

    realtime_usd = price_usd(
        model_id,
        {
            Unit.INPUT_TEXT_TOKEN: fresh_input_tokens,
            Unit.CACHED_INPUT_TEXT_TOKEN: cached_input_tokens,
            Unit.OUTPUT_TEXT_TOKEN: output_text_tokens,
            Unit.INPUT_AUDIO_SECOND: user_seconds,
            Unit.OUTPUT_AUDIO_SECOND: assistant_seconds,
        },
    )
    file_search_usd = shape.file_search_calls_per_conversation * FILE_SEARCH_RUB_PER_REQUEST / _EXOLVE_FX_USD_TO_RUB
    # Sentiment + outcome both billed at DEFAULT_AGENT_MODEL (see call.py).
    analysis_usd = 2 * price_usd(
        DEFAULT_AGENT_MODEL,
        {
            Unit.INPUT_TEXT_TOKEN: shape.analysis_input_tokens_per_call,
            Unit.OUTPUT_TEXT_TOKEN: shape.analysis_output_tokens_per_call,
        },
    )
    return {
        "realtime_usd": realtime_usd,
        "file_search_usd": file_search_usd,
        "analysis_usd": analysis_usd,
        "fresh_input_tokens": fresh_input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_text_tokens": output_text_tokens,
    }


def _telephony_cost_usd(shape: CallShape, rates: ProviderRates, mix: CallMix, use_byoc: bool) -> float:
    per_min = rates.sip_byoc_usd_per_minute if use_byoc else mix.blended_usd_per_minute(rates)
    return (shape.duration_seconds / 60.0) * per_min


@dataclass(frozen=True)
class CallBreakdown:
    realtime_usd: float
    file_search_usd: float
    analysis_usd: float
    pstn_usd: float

    @property
    def total_usd(self) -> float:
        return self.realtime_usd + self.file_search_usd + self.analysis_usd + self.pstn_usd


def compute_call_breakdown(
    shape: CallShape,
    rates: ProviderRates,
    mix: CallMix | None = None,
    use_byoc: bool = False,
) -> CallBreakdown:
    y = _yandex_costs(shape)
    breakdown = CallBreakdown(
        realtime_usd=y["realtime_usd"],
        file_search_usd=y["file_search_usd"],
        analysis_usd=y["analysis_usd"],
        pstn_usd=_telephony_cost_usd(shape, rates, mix or CallMix(), use_byoc),
    )
    # Self-check: total == sum of components (catch refactor regressions).
    components = breakdown.realtime_usd + breakdown.file_search_usd + breakdown.analysis_usd + breakdown.pstn_usd
    assert abs(breakdown.total_usd - components) < 1e-12, "breakdown reconciliation broken"
    return breakdown


@dataclass(frozen=True)
class MonthlyPL:
    # Plan + usage
    plan_name: str
    annual_billing: bool
    minutes_consumed: float
    included_minutes: int
    overage_minutes: float
    absorption_pct: float
    calls: int
    avg_duration_min: float

    # Revenue (ex-VAT)
    subscription_rub_ex_vat: float
    overage_rub_ex_vat: float
    revenue_rub_ex_vat: float

    # Direct costs of delivering the calls
    variable_cost_rub: float  # Yandex AI + PSTN + analysis + file_search
    fixed_cost_rub: float  # DID rental + SIP registration

    # Gross margin (per §6.1.1 floor check)
    gross_profit_rub: float  # revenue_ex_vat - var - fixed
    gross_margin_pct: float  # used by §6.1.1 invariant
    margin_floor_breach: bool  # True if gross_margin_pct < MIN_GROSS_MARGIN_PCT

    # Below-the-line business costs
    partner_tier: str  # "direct" / "consultant" / "integrator" / "strategist"
    partner_commission_rub: float  # taken off revenue ex-VAT
    cac_amortized_rub: float  # CAC / LTV months
    support_rub: float  # support cost for this customer
    payment_processor_rub: float  # % of gross customer payment
    opex_allocated_rub: float  # share of fleet fixed opex if applicable
    tax_rub: float  # corporate tax

    # Bottom line
    net_profit_rub: float  # after every line item
    net_margin_pct: float  # net_profit / revenue_ex_vat
    cost_per_call_rub: float
    breakeven_minutes: float


def _revenue_ex_vat(plan: BundlePlan, scenario: TenantScenario) -> tuple[float, float]:
    """Returns (subscription_ex_vat, overage_ex_vat). Subscription is the bundle
    fee (monthly or 1/12 of yearly). Overage is per-minute charges above the bundle."""
    base = (plan.yearly_price_rub / 12.0) if scenario.annual_billing else plan.monthly_price_rub
    overage_min = max(0.0, scenario.monthly_minutes_consumed - plan.included_minutes)
    overage = overage_min * plan.overage_rub_per_minute
    if scenario.customer_price_vat_included:
        return base / (1 + RU_VAT_RATE), overage / (1 + RU_VAT_RATE)
    return base, overage


def _partner_commission_rate(tier: PartnerTier, customer_age_months: int = 0) -> float:
    """§4.5 — startup bonus applies in the first 90 days (≈3 months). After
    the window the rate falls back to base. Стратег has no bonus (§4.5)."""
    if customer_age_months < tier.startup_window_months:
        return tier.base_commission_pct + tier.startup_bonus_pp
    return tier.base_commission_pct


def compute_monthly_pl(
    plan: BundlePlan,
    scenario: TenantScenario,
    shape: CallShape,
    rates: ProviderRates,
    fx_usd_to_rub: float,
    mix: CallMix | None = None,
    use_byoc: bool = False,
    partner_tier_key: str = "direct",
    customer_age_months: int = 12,  # past startup-bonus window by default
    business_costs: BusinessCosts | None = None,
    paying_customers_for_opex_split: int = 1,
) -> MonthlyPL:
    breakdown = compute_call_breakdown(shape, rates, mix=mix, use_byoc=use_byoc)
    per_call_rub = breakdown.total_usd * fx_usd_to_rub
    duration_min = shape.duration_seconds / 60.0
    calls = int(scenario.monthly_minutes_consumed / duration_min) if duration_min > 0 else 0
    variable_cost_rub = per_call_rub * calls

    fixed_usd = plan.dids_rented * rates.did_monthly_usd
    if use_byoc:
        fixed_usd += rates.sip_registration_monthly_usd
    fixed_cost_rub = fixed_usd * fx_usd_to_rub
    total_cost_rub = variable_cost_rub + fixed_cost_rub

    sub_ex_vat, overage_ex_vat = _revenue_ex_vat(plan, scenario)
    revenue_rub = sub_ex_vat + overage_ex_vat
    gross_profit = revenue_rub - total_cost_rub
    gross_margin_pct = (gross_profit / revenue_rub * 100.0) if revenue_rub > 0 else 0.0
    margin_floor_breach = gross_margin_pct < MIN_GROSS_MARGIN_PCT  # §6.1.1 invariant

    # Below-the-line costs (partner, CAC, support, processor, tax, opex)
    tier = PARTNER_TIERS.get(partner_tier_key, PARTNER_TIERS["direct"])
    commission_rate = _partner_commission_rate(tier, customer_age_months)
    partner_commission = revenue_rub * commission_rate

    biz = business_costs or BusinessCosts(
        cac_rub_per_paying_customer=0,
        expected_ltv_months=15,
        support_rub_per_customer_per_month=0,
        payment_processor_pct=0,
        tax_pct=0,
        fixed_opex_rub_monthly=0,
    )
    # CAC applies only to direct-channel customers — partner-attributed customers
    # carry partner_commission instead (the partner is the acquisition cost).
    cac_amortized = (
        biz.cac_rub_per_paying_customer / max(1.0, biz.expected_ltv_months) if partner_tier_key == "direct" else 0.0
    )
    support = biz.support_rub_per_customer_per_month
    # Payment processor fee charged on GROSS customer payment (VAT-inclusive).
    gross_customer_payment = (
        sub_ex_vat * (1 + RU_VAT_RATE) if scenario.customer_price_vat_included else sub_ex_vat
    ) + (overage_ex_vat * (1 + RU_VAT_RATE) if scenario.customer_price_vat_included else overage_ex_vat)
    processor = gross_customer_payment * (biz.payment_processor_pct / 100.0)
    opex_allocated = biz.fixed_opex_rub_monthly / max(1, paying_customers_for_opex_split)

    pretax_profit = gross_profit - partner_commission - cac_amortized - support - processor - opex_allocated
    if biz.tax_on_profit:
        tax = max(0.0, pretax_profit) * (biz.tax_pct / 100.0)
    else:
        # УСН доходы 6% — charged on revenue (gross customer payment, not ex-VAT)
        tax = gross_customer_payment * (biz.tax_pct / 100.0)
    net_profit = pretax_profit - tax
    net_margin_pct = (net_profit / revenue_rub * 100.0) if revenue_rub > 0 else 0.0

    overage_min = max(0.0, scenario.monthly_minutes_consumed - plan.included_minutes)
    absorption = (scenario.monthly_minutes_consumed / plan.included_minutes * 100.0) if plan.included_minutes else 0.0

    # Break-even minutes = usage threshold where monthly profit crosses zero.
    # Two regimes: within-bundle (revenue is flat subscription) and overage (revenue
    # grows with each marginal minute at the overage rate).
    #   profit(N within) = sub - fixed - N × cost_per_min
    #   profit(N past)   = sub + (N - ceiling) × overage_rate - fixed - N × cost_per_min
    cost_per_min_rub = per_call_rub / duration_min if duration_min > 0 else 0.0
    ex_vat_overage_rate = (
        plan.overage_rub_per_minute / (1 + RU_VAT_RATE)
        if scenario.customer_price_vat_included
        else plan.overage_rub_per_minute
    )
    overage_margin_per_min = ex_vat_overage_rate - cost_per_min_rub
    profit_at_zero = sub_ex_vat - fixed_cost_rub
    profit_at_ceiling = profit_at_zero - plan.included_minutes * cost_per_min_rub

    if cost_per_min_rub <= 0 or profit_at_zero <= 0:
        # Subscription alone can't even cover fixed costs → never profitable.
        breakeven_minutes = -1.0
    elif profit_at_ceiling >= 0 and overage_margin_per_min >= 0:
        # Profitable across the whole bundle AND each marginal overage minute is
        # profitable → never crosses zero. Strategically: "always profitable in this regime."
        breakeven_minutes = -1.0
    elif profit_at_ceiling < 0:
        # Goes negative inside the bundle, before overage even kicks in.
        breakeven_minutes = profit_at_zero / cost_per_min_rub
    else:
        # Profitable at ceiling, but overage drags us back down past it.
        breakeven_minutes = plan.included_minutes - profit_at_ceiling / overage_margin_per_min

    return MonthlyPL(
        plan_name=plan.name,
        annual_billing=scenario.annual_billing,
        minutes_consumed=scenario.monthly_minutes_consumed,
        included_minutes=plan.included_minutes,
        overage_minutes=overage_min,
        absorption_pct=absorption,
        calls=calls,
        avg_duration_min=duration_min,
        subscription_rub_ex_vat=sub_ex_vat,
        overage_rub_ex_vat=overage_ex_vat,
        revenue_rub_ex_vat=revenue_rub,
        variable_cost_rub=variable_cost_rub,
        fixed_cost_rub=fixed_cost_rub,
        gross_profit_rub=gross_profit,
        gross_margin_pct=gross_margin_pct,
        margin_floor_breach=margin_floor_breach,
        partner_tier=partner_tier_key,
        partner_commission_rub=partner_commission,
        cac_amortized_rub=cac_amortized,
        support_rub=support,
        payment_processor_rub=processor,
        opex_allocated_rub=opex_allocated,
        tax_rub=tax,
        net_profit_rub=net_profit,
        net_margin_pct=net_margin_pct,
        cost_per_call_rub=per_call_rub,
        breakeven_minutes=breakeven_minutes,
    )


# === Presets (match our actual plan tiers — see frontend/src/lib/constants.ts) ===

PRESETS: dict[str, BundlePlan] = {
    "sprout": BundlePlan(
        name="Sprout",
        monthly_price_rub=9_900,
        yearly_price_rub=99_000,
        included_minutes=1_000,
        overage_rub_per_minute=12,
        dids_rented=1,
    ),
    "tree": BundlePlan(
        name="Tree",
        monthly_price_rub=29_900,
        yearly_price_rub=299_000,
        included_minutes=3_500,
        overage_rub_per_minute=10,
        dids_rented=2,
    ),
    "oasis": BundlePlan(
        name="Oasis",
        monthly_price_rub=99_000,
        yearly_price_rub=990_000,
        included_minutes=15_000,
        overage_rub_per_minute=8,
        dids_rented=5,
    ),
}


# === Sensitivity grid =======================================================


def sensitivity_grid(
    plan: BundlePlan,
    scenario: TenantScenario,
    shape: CallShape,
    rates: ProviderRates,
    fx_usd_to_rub: float,
    mix: CallMix | None = None,
    use_byoc: bool = False,
    absorption_pcts: tuple[float, ...] = (50.0, 70.0, 100.0, 130.0, 200.0),
    duration_seconds_options: tuple[float, ...] = (120, 180, 240, 300, 420),
) -> list[dict]:
    """Margin grid: rows = avg call duration, cols = absorption % (of included_minutes).
    Above 100% means overage minutes; below 100% means under-utilisation."""
    rows = []
    for dur in duration_seconds_options:
        shape_at_dur = CallShape(
            duration_seconds=dur,
            assistant_talk_fraction=shape.assistant_talk_fraction,
            system_prompt_tokens=shape.system_prompt_tokens,
            tokens_per_audio_second=shape.tokens_per_audio_second,
            file_search_calls_per_conversation=shape.file_search_calls_per_conversation,
            analysis_input_tokens_per_call=shape.analysis_input_tokens_per_call,
            analysis_output_tokens_per_call=shape.analysis_output_tokens_per_call,
            turns_per_call=shape.turns_per_call,
            cross_call_cache_warmed=shape.cross_call_cache_warmed,
        )
        row: dict = {"duration_min": dur / 60}
        for absorb in absorption_pcts:
            scen = TenantScenario(
                monthly_minutes_consumed=plan.included_minutes * absorb / 100.0,
                annual_billing=scenario.annual_billing,
                customer_price_vat_included=scenario.customer_price_vat_included,
            )
            pl = compute_monthly_pl(plan, scen, shape_at_dur, rates, fx_usd_to_rub, mix=mix, use_byoc=use_byoc)
            row[f"absorb_{int(absorb)}"] = pl.gross_margin_pct  # §6.1.1 floor is on GROSS margin
        rows.append(row)
    return rows


# === Output formatters ======================================================


def _fmt_rub(amount: float) -> str:
    return f"{amount:,.2f} ₽".replace(",", " ").replace(".", ",")


def _fmt_pct(p: float) -> str:
    return f"{p:.1f}%"


def print_call_breakdown(
    shape: CallShape,
    rates: ProviderRates,
    fx_usd_to_rub: float,
    mix: CallMix | None = None,
    use_byoc: bool = False,
) -> None:
    b = compute_call_breakdown(shape, rates, mix=mix, use_byoc=use_byoc)
    y = _yandex_costs(shape)
    fresh, cached = y["fresh_input_tokens"], y["cached_input_tokens"]
    total_input = fresh + cached
    cache_hit_pct = (cached / total_input * 100) if total_input else 0.0
    print("\n=== Per-call cost breakdown ===\n")
    print(f"  Duration:            {shape.duration_seconds / 60:.1f} min")
    print(f"  Assistant talks:     {shape.assistant_talk_fraction * 100:.0f}% of duration")
    print(f"  file_search calls:   {shape.file_search_calls_per_conversation}")
    print(f"  Prompt tokens:       {shape.system_prompt_tokens}")
    print(f"  Audio token density: {shape.tokens_per_audio_second} tok/sec")
    print(
        f"  Turns / cache:       {shape.turns_per_call} turns → "
        f"{int(total_input)} input text tok ({int(cached)} cached, {cache_hit_pct:.1f}% hit "
        f"{'cross-call warm' if shape.cross_call_cache_warmed else 'cold start'})"
    )
    used_mix = mix or CallMix()
    pstn_label = (
        "BYOC SIP trunk"
        if use_byoc
        else (
            f"PSTN blend ({used_mix.inbound:.0%} in / "
            f"{used_mix.outbound_landline:.0%} landline / "
            f"{used_mix.outbound_mobile:.0%} mobile)"
        )
    )
    print(f"  Telephony mode:      {pstn_label}\n")

    lines = [
        ("Yandex realtime (audio + text)", b.realtime_usd),
        ("file_search", b.file_search_usd),
        (f"Sentiment + outcome ({MODEL_REGISTRY[DEFAULT_AGENT_MODEL].display_name})", b.analysis_usd),
        ("PSTN / SIP telephony", b.pstn_usd),
    ]
    for label, usd in lines:
        rub = usd * fx_usd_to_rub
        share = (usd / b.total_usd * 100) if b.total_usd else 0
        print(f"  {label:36s} ${usd:8.5f}  {_fmt_rub(rub):>12s}  ({share:4.1f}%)")
    print(f"  {'TOTAL':36s} ${b.total_usd:8.5f}  {_fmt_rub(b.total_usd * fx_usd_to_rub):>12s}")


def print_monthly_pl_table(pls: list[MonthlyPL]) -> None:
    """Two-row layout per scenario: gross then net stack, since adding every
    column to one row blows past terminal width."""
    print("\n=== Monthly P&L by plan (gross margin per §6.1.1 + net after all costs) ===\n")
    header = (
        f"  {'Plan':10s} {'Tier':>11s} {'Absorb':>7s} {'Used':>7s} "
        f"{'Revenue':>11s} {'GrossPft':>11s} {'Gross%':>7s} {'§6.1.1':>7s} "
        f"{'Partner':>10s} {'CAC':>8s} {'Support':>8s} {'Proc':>7s} {'Opex':>8s} {'Tax':>8s} "
        f"{'NetPft':>11s} {'Net%':>7s}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for pl in pls:
        floor_marker = "✗" if pl.margin_floor_breach else "✓"
        tier_label = PARTNER_TIERS.get(pl.partner_tier, PARTNER_TIERS["direct"]).name[:11]
        print(
            f"  {pl.plan_name:10s} {tier_label:>11s} "
            f"{_fmt_pct(pl.absorption_pct):>7s} {pl.minutes_consumed:>7,.0f} "
            f"{_fmt_rub(pl.revenue_rub_ex_vat):>11s} "
            f"{_fmt_rub(pl.gross_profit_rub):>11s} {_fmt_pct(pl.gross_margin_pct):>7s} {floor_marker:>7s} "
            f"{_fmt_rub(-pl.partner_commission_rub):>10s} "
            f"{_fmt_rub(-pl.cac_amortized_rub):>8s} "
            f"{_fmt_rub(-pl.support_rub):>8s} "
            f"{_fmt_rub(-pl.payment_processor_rub):>7s} "
            f"{_fmt_rub(-pl.opex_allocated_rub):>8s} "
            f"{_fmt_rub(-pl.tax_rub):>8s} "
            f"{_fmt_rub(pl.net_profit_rub):>11s} {_fmt_pct(pl.net_margin_pct):>7s}"
        )


def print_sensitivity_grid(grid: list[dict], plan: BundlePlan) -> None:
    print(
        f"\n=== Margin sensitivity for {plan.name} (rows = avg call duration, "
        f"cols = absorption % of {plan.included_minutes:,} included min) ===\n"
    )
    if not grid:
        return
    col_keys = sorted((k for k in grid[0] if k.startswith("absorb_")), key=lambda k: int(k.removeprefix("absorb_")))
    header = "  " + f"{'Duration':>10s}" + "".join(f"{k.removeprefix('absorb_') + '%':>10s}" for k in col_keys)
    print(header)
    print("  " + "-" * (len(header) - 2))
    for row in grid:
        line = "  " + f"{row['duration_min']:>9.1f} m"
        for k in col_keys:
            line += f"{_fmt_pct(row[k]):>10s}"
        print(line)


def _rates_provenance() -> dict:
    rt = MODEL_REGISTRY[DEFAULT_REALTIME_MODEL]
    agt = MODEL_REGISTRY[DEFAULT_AGENT_MODEL]
    return {
        "realtime_model": DEFAULT_REALTIME_MODEL,
        "realtime_rates_per_unit": {u.value: r for u, r in rt.rates.items()},
        "realtime_rate_currency": rt.currency.value,
        "agent_model": DEFAULT_AGENT_MODEL,
        "agent_rates_per_unit": {u.value: r for u, r in agt.rates.items()},
        "agent_rate_currency": agt.currency.value,
        "file_search_rub_per_request": FILE_SEARCH_RUB_PER_REQUEST,
    }


# === CLI ====================================================================


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Unit-economics simulator for alloya. Forecasts per-call cost and monthly P&L."
    )
    p.add_argument("--preset", choices=list(PRESETS.keys()), help="Use a preset plan (Sprout/Tree/Oasis)")
    p.add_argument("--all-presets", action="store_true", help="Run all plan presets side-by-side")
    p.add_argument(
        "--absorption",
        type=float,
        default=100.0,
        help="%% of included minutes consumed (default 100). > 100 = overage; < 100 = under-use",
    )
    p.add_argument(
        "--absorption-grid", action="store_true", help="In --all-presets, run 50/70/100/130/200%% absorption per plan"
    )
    p.add_argument("--annual", action="store_true", help="Customer prepaid annually (effective rate = yearly / 12)")
    p.add_argument("--avg-duration", type=float, default=240.0, help="Average call duration in seconds (default 240)")
    p.add_argument(
        "--assistant-talk", type=float, default=0.5, help="Fraction of call where assistant speaks (default 0.5)"
    )
    p.add_argument(
        "--file-search-calls", type=float, default=1.5, help="file_search invocations per call (default 1.5)"
    )
    p.add_argument(
        "--tokens-per-second", type=float, default=3.0, help="Tokens per second of audio transcript (default 3.0)"
    )
    p.add_argument("--prompt-tokens", type=int, default=2000, help="System prompt tokens (default 2000)")
    p.add_argument(
        "--turns-per-call",
        type=int,
        default=15,
        help="Assistant LLM turns per call. Drives realtime per-turn input billing + cache hit ratio (default 15).",
    )
    p.add_argument(
        "--cross-call-cache-warmed",
        action="store_true",
        help="Assume Yandex prompt cache stays warm across calls (system prompt = cached on turn 1). Default: cold start.",
    )
    p.add_argument(
        "--customer-vat-excluded",
        action="store_true",
        help="Treat customer price as ex-VAT (default: VAT-inclusive — matches public price list)",
    )
    _defaults = ProviderRates()
    p.add_argument(
        "--pstn-inbound",
        type=float,
        default=_defaults.pstn_inbound_usd_per_minute,
        help=f"Inbound PSTN USD/min ex-VAT (default {_defaults.pstn_inbound_usd_per_minute})",
    )
    p.add_argument(
        "--pstn-landline",
        type=float,
        default=_defaults.pstn_outbound_landline_usd_per_minute,
        help=f"Outbound landline USD/min (default {_defaults.pstn_outbound_landline_usd_per_minute})",
    )
    p.add_argument(
        "--pstn-mobile",
        type=float,
        default=_defaults.pstn_outbound_mobile_usd_per_minute,
        help=f"Outbound mobile USD/min (default {_defaults.pstn_outbound_mobile_usd_per_minute})",
    )
    p.add_argument(
        "--sip-byoc",
        type=float,
        default=_defaults.sip_byoc_usd_per_minute,
        help=f"BYOC SIP-trunk USD/min (default {_defaults.sip_byoc_usd_per_minute})",
    )
    p.add_argument(
        "--did-monthly",
        type=float,
        default=_defaults.did_monthly_usd,
        help=f"DID monthly rental USD ex-VAT (default {_defaults.did_monthly_usd})",
    )
    p.add_argument(
        "--sip-registration-monthly",
        type=float,
        default=_defaults.sip_registration_monthly_usd,
        help=f"SIP-registration monthly USD (default {_defaults.sip_registration_monthly_usd})",
    )
    p.add_argument("--dids", type=int, default=1, help="Number of DIDs rented (default 1)")
    p.add_argument("--use-byoc", action="store_true", help="Treat all traffic as BYOC SIP (no PSTN termination)")
    p.add_argument("--mix-inbound", type=float, default=0.5, help="Fraction of calls that are inbound (default 0.5)")
    p.add_argument("--mix-landline", type=float, default=0.1, help="Fraction outbound to landline (default 0.1)")
    p.add_argument("--mix-mobile", type=float, default=0.4, help="Fraction outbound to mobile (default 0.4)")
    p.add_argument(
        "--fx",
        type=float,
        default=float(os.environ.get("USD_TO_RUB", "77.0")),
        help="USD→RUB exchange rate (default: $USD_TO_RUB env or 77.0)",
    )
    # Partner program (mirrors alloya.ru/partner-agreement) =====
    p.add_argument(
        "--partner-tier",
        choices=list(PARTNER_TIERS.keys()),
        default="direct",
        help="Acquisition channel for this scenario (default: direct, no partner)",
    )
    p.add_argument(
        "--customer-age-months",
        type=int,
        default=12,
        help="Customer tenure (drives §4.5 startup bonus on Консультант/Интегратор for first 3 months)",
    )
    p.add_argument(
        "--all-channels",
        action="store_true",
        help="Run direct + all 3 partner tiers per preset for full channel comparison",
    )

    # Business costs ============================================
    bc_defaults = BusinessCosts()
    p.add_argument(
        "--cac",
        type=float,
        default=bc_defaults.cac_rub_per_paying_customer,
        help=f"CAC per paying customer in RUB (default {bc_defaults.cac_rub_per_paying_customer:,.0f})",
    )
    p.add_argument(
        "--ltv-months",
        type=float,
        default=bc_defaults.expected_ltv_months,
        help=f"Expected LTV months for CAC amortization (default {bc_defaults.expected_ltv_months})",
    )
    p.add_argument(
        "--support-per-customer",
        type=float,
        default=bc_defaults.support_rub_per_customer_per_month,
        help=f"Support cost RUB/customer/month (default {bc_defaults.support_rub_per_customer_per_month:,.0f})",
    )
    p.add_argument(
        "--processor-pct",
        type=float,
        default=bc_defaults.payment_processor_pct,
        help=f"Payment processor fee %% of gross payment (default {bc_defaults.payment_processor_pct})",
    )
    p.add_argument(
        "--tax-pct",
        type=float,
        default=bc_defaults.tax_pct,
        help=f"Corporate tax %% (default {bc_defaults.tax_pct} — УСН доходы; pass --tax-on-profit for 15%%/20%%)",
    )
    p.add_argument(
        "--tax-on-profit",
        action="store_true",
        help="Tax applies to profit (УСН доходы-расходы 15%% or ОOO 20%%) instead of revenue (УСН доходы 6%%)",
    )
    p.add_argument(
        "--fixed-opex-monthly",
        type=float,
        default=0.0,
        help="Fleet-level fixed opex (R&D, hosting, office) RUB/month — split across --paying-customers",
    )
    p.add_argument(
        "--paying-customers",
        type=int,
        default=1,
        help="Paying customer count for opex amortization (default 1, i.e. per-customer view)",
    )

    p.add_argument("--sensitivity", action="store_true", help="Print volume × duration sensitivity grid")
    p.add_argument("--json", action="store_true", help="Emit machine-readable JSON instead of tables")
    p.add_argument("--show-rates", action="store_true", help="Print sourced rate provenance and exit")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.show_rates:
        print(json.dumps(_rates_provenance(), indent=2, ensure_ascii=False))
        return 0

    shape = CallShape(
        duration_seconds=args.avg_duration,
        assistant_talk_fraction=args.assistant_talk,
        system_prompt_tokens=args.prompt_tokens,
        tokens_per_audio_second=args.tokens_per_second,
        file_search_calls_per_conversation=args.file_search_calls,
        turns_per_call=args.turns_per_call,
        cross_call_cache_warmed=args.cross_call_cache_warmed,
    )
    rates = ProviderRates(
        pstn_inbound_usd_per_minute=args.pstn_inbound,
        pstn_outbound_landline_usd_per_minute=args.pstn_landline,
        pstn_outbound_mobile_usd_per_minute=args.pstn_mobile,
        sip_byoc_usd_per_minute=args.sip_byoc,
        did_monthly_usd=args.did_monthly,
        sip_registration_monthly_usd=args.sip_registration_monthly,
    )
    mix = CallMix(inbound=args.mix_inbound, outbound_landline=args.mix_landline, outbound_mobile=args.mix_mobile)

    plans: list[BundlePlan] = []
    if args.all_presets:
        plans = list(PRESETS.values())
    elif args.preset:
        plans = [PRESETS[args.preset]]

    if not plans:
        if args.json:
            b = compute_call_breakdown(shape, rates, mix=mix, use_byoc=args.use_byoc)
            print(json.dumps({**asdict(b), "total_usd": b.total_usd, "shape": asdict(shape)}, indent=2))
        else:
            print_call_breakdown(shape, rates, args.fx, mix=mix, use_byoc=args.use_byoc)
        return 0

    biz = BusinessCosts(
        cac_rub_per_paying_customer=args.cac,
        expected_ltv_months=args.ltv_months,
        support_rub_per_customer_per_month=args.support_per_customer,
        payment_processor_pct=args.processor_pct,
        tax_pct=args.tax_pct,
        tax_on_profit=args.tax_on_profit,
        fixed_opex_rub_monthly=args.fixed_opex_monthly,
    )

    channels = list(PARTNER_TIERS.keys()) if args.all_channels else [args.partner_tier]
    pl_rows: list[MonthlyPL] = []
    for plan in plans:
        absorptions = (50.0, 70.0, 100.0, 130.0, 200.0) if args.absorption_grid else (args.absorption,)
        for absorb in absorptions:
            scen = TenantScenario(
                monthly_minutes_consumed=plan.included_minutes * absorb / 100.0,
                annual_billing=args.annual,
                customer_price_vat_included=not args.customer_vat_excluded,
            )
            pl_rows.extend(
                compute_monthly_pl(
                    plan,
                    scen,
                    shape,
                    rates,
                    args.fx,
                    mix=mix,
                    use_byoc=args.use_byoc,
                    partner_tier_key=channel,
                    customer_age_months=args.customer_age_months,
                    business_costs=biz,
                    paying_customers_for_opex_split=args.paying_customers,
                )
                for channel in channels
            )

    if args.json:
        payload = {
            "shape": asdict(shape),
            "rates": asdict(rates),
            "call_mix": asdict(mix),
            "use_byoc": args.use_byoc,
            "fx_usd_to_rub": args.fx,
            "monthly_pl": [asdict(p) for p in pl_rows],
            "provenance": _rates_provenance(),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print_call_breakdown(shape, rates, args.fx, mix=mix, use_byoc=args.use_byoc)
    print_monthly_pl_table(pl_rows)

    if args.sensitivity and plans:
        scenario = TenantScenario(
            monthly_minutes_consumed=float(plans[0].included_minutes),
            annual_billing=args.annual,
            customer_price_vat_included=not args.customer_vat_excluded,
        )
        grid = sensitivity_grid(plans[0], scenario, shape, rates, args.fx, mix=mix, use_byoc=args.use_byoc)
        print_sensitivity_grid(grid, plans[0])

    return 0


if __name__ == "__main__":
    sys.exit(main())
