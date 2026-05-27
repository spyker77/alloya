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
# Telephony PSTN / DID rental: provider-specific (Voximplant, Tochka BYOC).
#   Defaults below are public list rates — override via CLI for what-ifs.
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
from pathlib import Path

_backend_root = str(Path(__file__).resolve().parent.parent.parent)
if _backend_root not in sys.path:
    sys.path.insert(0, _backend_root)

from src.ai.models import DEFAULT_AGENT_MODEL, DEFAULT_REALTIME_MODEL, MODEL_REGISTRY, Unit, price_usage

# === Sourced external rates (lock these) ====================================

# Yandex file_search billing: $2.459016 per 1000 requests, excl. VAT.
# Source: https://aistudio.yandex.ru/docs/ru/ai-studio/pricing.html?tabs=pricing_prices-usd
FILE_SEARCH_USD_PER_REQUEST: float = 2.459016 / 1000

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
    """External-provider rates. Not in our codebase — sourced per region/carrier.

    Defaults below are Voximplant Russia public list prices (USD ex-VAT) as
    quoted on https://voximplant.ru/pricing — verified 2026-05-27.
    Override via CLI for negotiated contracts or other providers (Tochka, etc.).
    """

    # Voximplant — Inbound PSTN to Russian local DID. Cheapest leg.
    pstn_inbound_usd_per_minute: float = 0.003

    # Voximplant — Outbound to Russian landline (fixed-line). "от $0.013/мин".
    pstn_outbound_landline_usd_per_minute: float = 0.013

    # Voximplant — Outbound to Russian mobile. "от $0.024/мин".
    pstn_outbound_mobile_usd_per_minute: float = 0.024

    # Voximplant — BYOC (customer SIP trunk ↔ Voximplant platform).
    # Voice traffic only, customer pays their own PSTN termination.
    sip_byoc_usd_per_minute: float = 0.004

    # Voximplant — Russian city number monthly rental (no setup fee).
    did_monthly_usd: float = 4.90

    # Voximplant — SIP registration (for BYOC trunks).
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


# === Cost primitives ========================================================


def _yandex_costs(shape: CallShape, model_id: str = DEFAULT_REALTIME_MODEL) -> dict:
    """Returns realtime + analysis + file_search USD costs as a dict."""
    assistant_seconds = shape.duration_seconds * shape.assistant_talk_fraction
    user_seconds = shape.duration_seconds - assistant_seconds
    # System prompt is sent once per session (Yandex caches across turns).
    input_text_tokens = shape.system_prompt_tokens + int(user_seconds * shape.tokens_per_audio_second)
    output_text_tokens = int(assistant_seconds * shape.tokens_per_audio_second)

    realtime_usd = price_usage(
        model_id,
        {
            Unit.INPUT_TEXT_TOKEN: input_text_tokens,
            Unit.OUTPUT_TEXT_TOKEN: output_text_tokens,
            Unit.INPUT_AUDIO_SECOND: user_seconds,
            Unit.OUTPUT_AUDIO_SECOND: assistant_seconds,
        },
    )
    file_search_usd = shape.file_search_calls_per_conversation * FILE_SEARCH_USD_PER_REQUEST
    # Sentiment + outcome both billed at DEFAULT_AGENT_MODEL (see call.py).
    analysis_usd = 2 * price_usage(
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
    plan_name: str
    annual_billing: bool
    minutes_consumed: float
    included_minutes: int
    overage_minutes: float
    absorption_pct: float
    calls: int
    avg_duration_min: float
    subscription_rub_ex_vat: float
    overage_rub_ex_vat: float
    revenue_rub_ex_vat: float
    variable_cost_rub: float
    fixed_cost_rub: float
    total_cost_rub: float
    gross_profit_rub: float
    margin_pct: float
    cost_per_call_rub: float
    breakeven_minutes: float  # minutes of usage where revenue = cost (fixed + variable)


def _revenue_ex_vat(plan: BundlePlan, scenario: TenantScenario) -> tuple[float, float]:
    """Returns (subscription_ex_vat, overage_ex_vat). Subscription is the bundle
    fee (monthly or 1/12 of yearly). Overage is per-minute charges above the bundle."""
    base = (plan.yearly_price_rub / 12.0) if scenario.annual_billing else plan.monthly_price_rub
    overage_min = max(0.0, scenario.monthly_minutes_consumed - plan.included_minutes)
    overage = overage_min * plan.overage_rub_per_minute
    if scenario.customer_price_vat_included:
        return base / (1 + RU_VAT_RATE), overage / (1 + RU_VAT_RATE)
    return base, overage


def compute_monthly_pl(
    plan: BundlePlan,
    scenario: TenantScenario,
    shape: CallShape,
    rates: ProviderRates,
    fx_usd_to_rub: float,
    mix: CallMix | None = None,
    use_byoc: bool = False,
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
    profit = revenue_rub - total_cost_rub
    margin_pct = (profit / revenue_rub * 100.0) if revenue_rub > 0 else 0.0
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
        total_cost_rub=total_cost_rub,
        gross_profit_rub=profit,
        margin_pct=margin_pct,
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
        )
        row: dict = {"duration_min": dur / 60}
        for absorb in absorption_pcts:
            scen = TenantScenario(
                monthly_minutes_consumed=plan.included_minutes * absorb / 100.0,
                annual_billing=scenario.annual_billing,
                customer_price_vat_included=scenario.customer_price_vat_included,
            )
            pl = compute_monthly_pl(plan, scen, shape_at_dur, rates, fx_usd_to_rub, mix=mix, use_byoc=use_byoc)
            row[f"absorb_{int(absorb)}"] = pl.margin_pct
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
    print("\n=== Per-call cost breakdown ===\n")
    print(f"  Duration:            {shape.duration_seconds / 60:.1f} min")
    print(f"  Assistant talks:     {shape.assistant_talk_fraction * 100:.0f}% of duration")
    print(f"  file_search calls:   {shape.file_search_calls_per_conversation}")
    print(f"  Prompt tokens:       {shape.system_prompt_tokens}")
    print(f"  Audio token density: {shape.tokens_per_audio_second} tok/sec")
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
        ("Sentiment + outcome (YandexGPT)", b.analysis_usd),
        ("PSTN / SIP telephony", b.pstn_usd),
    ]
    for label, usd in lines:
        rub = usd * fx_usd_to_rub
        share = (usd / b.total_usd * 100) if b.total_usd else 0
        print(f"  {label:36s} ${usd:8.5f}  {_fmt_rub(rub):>12s}  ({share:4.1f}%)")
    print(f"  {'TOTAL':36s} ${b.total_usd:8.5f}  {_fmt_rub(b.total_usd * fx_usd_to_rub):>12s}")


def print_monthly_pl_table(pls: list[MonthlyPL]) -> None:
    print("\n=== Monthly P&L by plan ===\n")
    header = (
        f"  {'Plan':10s} {'Bill':>5s} {'Absorb':>7s} {'Used min':>9s} {'Overage':>8s} "
        f"{'Sub':>11s} {'Over':>11s} {'Revenue':>12s} {'Var cost':>11s} {'Fixed':>9s} "
        f"{'Profit':>11s} {'Margin':>8s} {'BE min':>8s}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for pl in pls:
        be_str = f"{pl.breakeven_minutes:,.0f}".replace(",", " ") if pl.breakeven_minutes > 0 else "n/a"
        bill = "year" if pl.annual_billing else "month"
        print(
            f"  {pl.plan_name:10s} {bill:>5s} {_fmt_pct(pl.absorption_pct):>7s} "
            f"{pl.minutes_consumed:>9,.0f} {pl.overage_minutes:>8,.0f} "
            f"{_fmt_rub(pl.subscription_rub_ex_vat):>11s} "
            f"{_fmt_rub(pl.overage_rub_ex_vat):>11s} "
            f"{_fmt_rub(pl.revenue_rub_ex_vat):>12s} "
            f"{_fmt_rub(pl.variable_cost_rub):>11s} "
            f"{_fmt_rub(pl.fixed_cost_rub):>9s} "
            f"{_fmt_rub(pl.gross_profit_rub):>11s} "
            f"{_fmt_pct(pl.margin_pct):>8s} {be_str:>8s}"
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
    rt = MODEL_REGISTRY[DEFAULT_REALTIME_MODEL].rates
    agt = MODEL_REGISTRY[DEFAULT_AGENT_MODEL].rates
    return {
        "realtime_model": DEFAULT_REALTIME_MODEL,
        "realtime_rates_usd_per_unit": {u.value: r for u, r in rt.items()},
        "agent_model": DEFAULT_AGENT_MODEL,
        "agent_rates_usd_per_unit": {u.value: r for u, r in agt.items()},
        "file_search_usd_per_request": FILE_SEARCH_USD_PER_REQUEST,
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

    pl_rows: list[MonthlyPL] = []
    for plan in plans:
        absorptions = (50.0, 70.0, 100.0, 130.0, 200.0) if args.absorption_grid else (args.absorption,)
        for absorb in absorptions:
            scen = TenantScenario(
                monthly_minutes_consumed=plan.included_minutes * absorb / 100.0,
                annual_billing=args.annual,
                customer_price_vat_included=not args.customer_vat_excluded,
            )
            pl_rows.append(compute_monthly_pl(plan, scen, shape, rates, args.fx, mix=mix, use_byoc=args.use_byoc))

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
