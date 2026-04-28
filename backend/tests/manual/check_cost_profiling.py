"""Per-call cost profiling — revenue vs. full COGS breakdown.

Uses an AI-to-AI loopback call (caller assistant → restaurant assistant with
knowledge base) to produce representative cost data covering the full cost
surface: realtime tokens, RAG search, embedding, outcome classification,
and time parsing.

Realtime token costs are read from the DB ``cost_details`` JSON column (not
exposed via the public API — internal data only).  Post-call AI costs (outcome
classification, embedding) are read from the ``cost_events``
table.  Twilio voice costs use the actual charge from the Twilio call resource
when available, falling back to rate-based estimation.

Usage:
    # Single round — full P&L report for both call legs
    python check_cost_profiling.py

    # 5 rounds for statistical reliability
    python check_cost_profiling.py --rounds 5

    # Analyze an existing call (no new call)
    python check_cost_profiling.py --skip-call --call-id <uuid>

    # Custom DB URL (if not using default dev compose)
    python check_cost_profiling.py --skip-call --call-id <uuid> \\
        --db-url "postgresql+asyncpg://postgres:postgres@localhost:5432/alloya"

Requires:
    - Running backend (make up)
    - Database accessible from host (port 5432 mapped)
    - Twilio credentials in environment (TWILIO_ACCOUNT_SID, TWILIO_AUTH_SID, TWILIO_AUTH_TOKEN)
    - pip install twilio httpx  (already in backend deps)
"""

import argparse
import math
import os
import statistics
import sys
import time
from pathlib import Path

import httpx
from _helper import (
    DEFAULT_DB_URL,
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    fetch_cost_details_from_db,
    fetch_cost_events_from_db,
    find_inbound_call,
    get_auth_headers,
    get_or_create_assistant_by_name,
    get_realtime_pricing_ref,
    link_document_to_assistant,
    monitor_call,
    upload_knowledge_document,
    wait_for_processing,
)

# Twilio add-on rates (USD)
TWILIO_RECORDING_PER_MIN_USD = 0.0025
TWILIO_DE_LOCAL_NUMBER_MONTHLY_USD = 1.15
TWILIO_DE_OUTBOUND_MOBILE_PER_MIN_USD = 0.0420
TWILIO_DE_OUTBOUND_LANDLINE_PER_MIN_USD = 0.0210
TWILIO_DE_INBOUND_LOCAL_PER_MIN_USD = 0.0100

# Customer billing
CUSTOMER_RATE_EUR_PER_MIN = 0.15

# EUR/USD approximate exchange rate (update as needed)
EUR_USD_RATE = 1.16

# Default monthly call volume for amortizing fixed costs
DEFAULT_MONTHLY_CALLS = 300

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME_PREFIX = "Cost Profiling"
DEFAULT_ROUND_DELAY = 15


# ---------------------------------------------------------------------------
# Twilio helpers
# ---------------------------------------------------------------------------


def get_twilio_client():
    """Initialize Twilio client from environment variables."""
    try:
        from twilio.rest import Client
    except ImportError:
        print("   twilio package not installed. Run: pip install twilio")
        return None

    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_sid = os.environ.get("TWILIO_AUTH_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")

    if not all([account_sid, auth_sid, auth_token]):
        print("   Twilio credentials not in environment -- skipping Twilio cost fetch")
        print("   Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_SID, TWILIO_AUTH_TOKEN")
        return None

    return Client(auth_sid, auth_token, account_sid=account_sid)


def fetch_twilio_call(client, call_sid: str) -> dict | None:
    """Fetch call resource from Twilio REST API to get actual price."""
    if not client or not call_sid:
        return None

    print(f"\n   Fetching Twilio call resource for {call_sid}...")

    # Twilio may take a few seconds to finalize pricing after call ends.
    for attempt in range(5):
        try:
            call = client.calls(call_sid).fetch()
            price = call.price
            price_unit = call.price_unit

            if price is not None:
                print(f"   Twilio price: {price} {price_unit}")
                return {
                    "price": abs(float(price)),  # Twilio returns negative
                    "price_unit": price_unit or "USD",
                    "duration": int(call.duration or 0),
                    "direction": call.direction,
                    "from": call.from_formatted,
                    "to": call.to_formatted,
                    "status": call.status,
                }

            if attempt < 4:
                print(f"   Price not yet available, retrying in 5s... (attempt {attempt + 1}/5)")
                time.sleep(5)

        except Exception as e:
            print(f"   Error fetching Twilio call: {e}")
            return None

    print("   Twilio price not available after 25s -- will estimate from duration")
    return None


def fetch_twilio_voice_pricing(client, country_code: str = "RU") -> dict | None:
    """Fetch Twilio voice pricing for a country."""
    if not client:
        return None

    try:
        print(f"\n   Fetching Twilio voice pricing for {country_code}...")
        pricing = client.pricing.v2.voice.countries(country_code).fetch()

        outbound = {}
        for prefix_price in pricing.outbound_prefix_prices:
            for prefix in prefix_price.get("destination_prefixes", []):
                outbound[prefix] = {
                    "base_price": float(prefix_price.get("base_price", 0)),
                    "current_price": float(prefix_price.get("current_price", 0)),
                }

        inbound = {}
        for ip in pricing.inbound_call_prices:
            inbound[ip.get("number_type", "unknown")] = {
                "base_price": float(ip.get("base_price", 0)),
                "current_price": float(ip.get("current_price", 0)),
            }

        print(f"   Got pricing for {pricing.country} ({pricing.price_unit})")
        return {
            "country": pricing.country,
            "price_unit": pricing.price_unit,
            "outbound": outbound,
            "inbound": inbound,
        }
    except Exception as e:
        print(f"   Could not fetch Twilio pricing: {e}")
        return None


# ---------------------------------------------------------------------------
# Call data helpers
# ---------------------------------------------------------------------------


def fetch_call_data(base_url: str, auth_headers: dict, call_id: str, max_retries: int = 10) -> dict | None:
    """Fetch call data, retrying until the call reaches a terminal status."""
    print(f"\n   Fetching call data for {call_id}...")

    for attempt in range(max_retries):
        try:
            response = httpx.get(f"{base_url}/api/calls/{call_id}/status", headers=auth_headers, timeout=10)

            if response.status_code != 200:
                print(f"   HTTP {response.status_code}: {response.text}")
                return None

            data = response.json()
            status = data.get("status", "unknown")

            if status in ("completed", "error"):
                print(f"   Call data retrieved (status={status})")
                return data

            if attempt < max_retries - 1:
                print(f"   Waiting for call to finish... ({status}, attempt {attempt + 1}/{max_retries})")
                time.sleep(3)

        except Exception as e:
            print(f"   Error: {e}")
            if attempt < max_retries - 1:
                time.sleep(3)

    print("   Timed out waiting for call data")
    return None


def fetch_call_detail(base_url: str, auth_headers: dict, call_id: str) -> dict | None:
    """Fetch the full call record (includes call_sid, direction, etc.)."""
    try:
        response = httpx.get(f"{base_url}/api/calls/{call_id}", headers=auth_headers, timeout=10)
        if response.status_code == 200:
            return response.json()
    except Exception as e:
        print(f"   Could not fetch call detail: {e}")
    return None


def collect_round_data(
    base_url: str,
    auth_headers: dict,
    twilio_client,
    call_id: str,
    model: str,
    monthly_calls: int,
    db_url: str,
) -> dict | None:
    """Fetch all cost data for a completed call and compute breakdown."""
    # 1. Our call data (API — duration, status, messages)
    call_data = fetch_call_data(base_url, auth_headers, call_id)
    if not call_data:
        print("   Could not fetch call data -- skipping round")
        return None

    # 2. Full call record (API — call_sid, direction, etc.)
    call_detail = fetch_call_detail(base_url, auth_headers, call_id)

    # 3. cost_details from DB (internal data, not in the public API)
    cost_details = fetch_cost_details_from_db(call_id, db_url)
    if not cost_details:
        print("   WARNING: cost_details not available -- realtime token costs will be zero")

    # 4. Twilio call resource (actual voice price)
    call_sid = (call_detail or {}).get("call_sid")
    twilio_data = fetch_twilio_call(twilio_client, call_sid) if call_sid else None

    # 5. cost_events from DB (post-call AI costs)
    cost_events = fetch_cost_events_from_db(call_id, db_url)

    # 6. Compute breakdown
    return compute_cost_breakdown(
        call_data=call_data,
        call_detail=call_detail,
        cost_details=cost_details,
        twilio_data=twilio_data,
        cost_events=cost_events,
        model=model,
        monthly_calls=monthly_calls,
    )


# ---------------------------------------------------------------------------
# Cost computation
# ---------------------------------------------------------------------------


def _sum_cost_events(cost_events: list[dict], category: str) -> tuple[float, str, dict]:
    """Sum cost_events for a category. Returns (total_amount, source, merged_detail)."""
    total = 0.0
    source = ""
    merged_detail: dict = {}
    for ev in cost_events:
        if ev["category"] == category:
            total += ev["amount"]
            source = ev["source"]  # last source wins (all same model per category)
            for k, v in ev["detail"].items():
                if isinstance(v, int | float):
                    merged_detail[k] = merged_detail.get(k, 0) + v
    return total, source, merged_detail


def compute_cost_breakdown(
    call_data: dict,
    call_detail: dict | None,
    cost_details: dict | None,
    twilio_data: dict | None,
    cost_events: list[dict],
    model: str,
    monthly_calls: int,
) -> dict:
    """Compute full cost breakdown from all available data."""
    duration = call_data.get("duration") or 0
    duration_min = duration / 60.0
    cost_details = cost_details or {}
    tokens = cost_details.get("tokens") or {}

    # --- Realtime token costs (from DB cost_details — actual provider data) ---
    realtime_text_usd = cost_details.get("price_text_usd", 0)
    realtime_audio_usd = cost_details.get("price_audio_usd", 0)
    realtime_total_usd = cost_details.get("price_total_usd", 0)

    # --- Twilio voice cost ---
    if twilio_data and twilio_data.get("price"):
        twilio_call_usd = twilio_data["price"]
        twilio_source = "Twilio API (actual)"
    else:
        # Estimate: assume mobile rate for outbound
        twilio_call_usd = duration_min * TWILIO_DE_OUTBOUND_MOBILE_PER_MIN_USD
        twilio_source = f"estimated (mobile rate ${TWILIO_DE_OUTBOUND_MOBILE_PER_MIN_USD}/min)"

    twilio_recording_usd = duration_min * TWILIO_RECORDING_PER_MIN_USD
    twilio_number_amortized_usd = TWILIO_DE_LOCAL_NUMBER_MONTHLY_USD / max(monthly_calls, 1)
    twilio_total_usd = twilio_call_usd + twilio_recording_usd + twilio_number_amortized_usd

    # --- Post-call AI costs (from cost_events — real data) ---
    # Named categories we display as dedicated line items.
    # Values must match CostCategoryEnum .value strings (lowercase).
    NAMED_CATEGORIES = [
        "outcome_classification",
        "sentiment_analysis",
        "embedding",
        "time_parsing",
        "self_learning",
    ]

    category_costs: dict[str, tuple[float, str, dict]] = {}
    for cat in NAMED_CATEGORIES:
        category_costs[cat] = _sum_cost_events(cost_events, cat)

    outcome_total_usd, outcome_source, outcome_detail = category_costs["outcome_classification"]
    sentiment_total_usd, sentiment_source, sentiment_detail = category_costs["sentiment_analysis"]
    embedding_total_usd, embedding_source, embedding_detail = category_costs["embedding"]
    time_parsing_total_usd, time_parsing_source, time_parsing_detail = category_costs["time_parsing"]
    self_learning_total_usd, self_learning_source, self_learning_detail = category_costs["self_learning"]

    # Catch any unknown categories (future-proof).
    # realtime_tokens is handled separately via cost_details, so exclude it here.
    known = set(NAMED_CATEGORIES) | {"realtime_tokens", "telephony_voice", "telephony_sms"}
    other_ai_usd = sum(ev["amount"] for ev in cost_events if ev["category"] not in known)

    postcall_total_usd = sum(t for t, _, _ in category_costs.values()) + other_ai_usd

    # --- Totals ---
    total_cogs_usd = realtime_total_usd + twilio_total_usd + postcall_total_usd

    # --- Revenue ---
    revenue_eur = duration / 60.0 * CUSTOMER_RATE_EUR_PER_MIN
    revenue_usd = revenue_eur * EUR_USD_RATE

    # --- Margin ---
    margin_usd = revenue_usd - total_cogs_usd
    margin_pct = (margin_usd / revenue_usd * 100) if revenue_usd > 0 else 0

    # --- Break-even rate ---
    breakeven_eur_per_min = (total_cogs_usd / EUR_USD_RATE) / duration_min if duration_min > 0 else 0

    return {
        "call_id": call_data.get("call_id") or (call_detail or {}).get("id", "unknown"),
        "duration": duration,
        "duration_min": duration_min,
        "model": model,
        "direction": (call_detail or {}).get("direction", "unknown"),
        "called_number": (call_detail or {}).get("called_number", "unknown"),
        "call_sid": (call_detail or {}).get("call_sid"),
        # Tokens
        "tokens": tokens,
        # Realtime
        "realtime_text_usd": realtime_text_usd,
        "realtime_audio_usd": realtime_audio_usd,
        "realtime_total_usd": realtime_total_usd,
        # Twilio
        "twilio_call_usd": twilio_call_usd,
        "twilio_source": twilio_source,
        "twilio_recording_usd": twilio_recording_usd,
        "twilio_number_amortized_usd": twilio_number_amortized_usd,
        "twilio_total_usd": twilio_total_usd,
        # Post-call AI (real data from cost_events)
        "outcome_total_usd": outcome_total_usd,
        "outcome_source": outcome_source,
        "outcome_detail": outcome_detail,
        "sentiment_total_usd": sentiment_total_usd,
        "sentiment_source": sentiment_source,
        "sentiment_detail": sentiment_detail,
        "embedding_total_usd": embedding_total_usd,
        "embedding_source": embedding_source,
        "embedding_detail": embedding_detail,
        "time_parsing_total_usd": time_parsing_total_usd,
        "time_parsing_source": time_parsing_source,
        "time_parsing_detail": time_parsing_detail,
        "self_learning_total_usd": self_learning_total_usd,
        "self_learning_source": self_learning_source,
        "self_learning_detail": self_learning_detail,
        "other_ai_usd": other_ai_usd,
        "postcall_total_usd": postcall_total_usd,
        # Totals
        "total_cogs_usd": total_cogs_usd,
        "revenue_eur": revenue_eur,
        "revenue_usd": revenue_usd,
        "margin_usd": margin_usd,
        "margin_pct": margin_pct,
        "breakeven_eur_per_min": breakeven_eur_per_min,
    }


# ---------------------------------------------------------------------------
# Report printer (single call)
# ---------------------------------------------------------------------------


def print_cost_report(b: dict, twilio_rates: dict | None) -> None:
    """Print the full cost profiling report for a single call."""
    tokens = b["tokens"]
    W = 66  # inner width

    def line(text: str = "") -> str:
        return f"|  {text:<{W - 2}}|"

    def sep(char: str = "-") -> str:
        return f"+{'=' * W}+" if char == "=" else line(char * (W - 4))

    def tok_line(label: str, count: int, rate: float, cost: float) -> str:
        return f"{label:<26} {count:>7,} tok x ${rate:.2f}/M     = ${cost:.4f}"

    print()
    print(f"+{'=' * W}+")
    print(f"|{'CALL COST PROFILE':^{W}}|")
    print(f"+{'=' * W}+")
    print(line(f"Call ID:     {b['call_id']}"))
    print(line(f"Duration:    {b['duration']} seconds ({b['duration_min']:.1f} min)"))
    print(line(f"Model:       {b['model']}"))
    print(line(f"Direction:   {b['direction']} -> {b['called_number']}"))
    if b.get("call_sid"):
        print(line(f"Twilio SID:  {b['call_sid']}"))
    print(f"+{'=' * W}+")
    print(line())

    # Revenue
    print(line("REVENUE"))
    print(sep())
    dur_str = f"{b['duration']}s"
    print(
        line(f"Customer billing    {dur_str} x EUR {CUSTOMER_RATE_EUR_PER_MIN}/min       = EUR {b['revenue_eur']:.4f}")
    )
    print(line(f"                    (approx ${b['revenue_usd']:.4f} @ {EUR_USD_RATE} EUR/USD)"))
    print(line())

    # COGS: Realtime tokens
    print(line("PROVIDER COSTS (COGS)"))
    print(sep())
    print(line("Realtime tokens"))

    ref = get_realtime_pricing_ref(b["model"])
    input_text = tokens.get("input_text", 0)
    cached_input_text = tokens.get("cached_input_text", 0)
    output_text = tokens.get("output_text", 0)
    input_audio = tokens.get("input_audio", 0)
    cached_input_audio = tokens.get("cached_input_audio", 0)
    output_audio = tokens.get("output_audio", 0)

    # Compute individual line costs from tokens x pricing
    token_lines = [
        ("Text input", input_text, ref.get("input_text", 0)),
        ("Text input (cached)", cached_input_text, ref.get("cached_input_text", 0)),
        ("Text output", output_text, ref.get("output_text", 0)),
        ("Audio input", input_audio, ref.get("input_audio", 0)),
        ("Audio input (cached)", cached_input_audio, ref.get("cached_input_audio", 0)),
        ("Audio output", output_audio, ref.get("output_audio", 0)),
    ]
    for label, count, rate in token_lines:
        cost = count * rate / 1_000_000
        print(line(f"  {tok_line(label, count, rate, cost)}"))

    print(sep())
    print(line(f"  {'Subtotal realtime':<46} = ${b['realtime_total_usd']:.4f}"))
    print(line())

    # COGS: Twilio
    print(line("Twilio voice"))
    print(line(f"  Call charge ({b['twilio_source']:<30}) = ${b['twilio_call_usd']:.4f}"))
    print(line(f"  Recording ({b['duration']}s){'':<30} = ${b['twilio_recording_usd']:.4f}"))
    print(
        line(
            f"  Number rental (amortized/{DEFAULT_MONTHLY_CALLS} calls/mo)"
            f"{'':<8} ~ ${b['twilio_number_amortized_usd']:.4f}"
        )
    )
    print(sep())
    print(line(f"  {'Subtotal Twilio':<46} = ${b['twilio_total_usd']:.4f}"))
    print(line())

    # COGS: Post-call AI
    has_postcall = b["postcall_total_usd"] > 0
    print(line("Post-call AI" + ("" if has_postcall else " (no cost events recorded)")))
    if has_postcall:

        def _ai_line(label: str, source: str, detail: dict, total: float, chat: bool) -> None:
            full_label = f"{label} ({source})" if source else label
            if detail:
                if chat:
                    tok_info = f" ({detail.get('input_tokens', 0):,}+{detail.get('output_tokens', 0):,} tok)"
                else:
                    tok_info = f" ({detail.get('input_tokens', 0):,} tok)"
            else:
                tok_info = ""
            print(line(f"  {full_label}{tok_info:<20} = ${total:.6f}"))

        _ai_line("Outcome", b["outcome_source"], b["outcome_detail"], b["outcome_total_usd"], True)
        _ai_line("Sentiment", b["sentiment_source"], b["sentiment_detail"], b["sentiment_total_usd"], True)

        _ai_line("Embedding", b["embedding_source"], b["embedding_detail"], b["embedding_total_usd"], False)

        if b["time_parsing_total_usd"] > 0:
            _ai_line(
                "Time parsing", b["time_parsing_source"], b["time_parsing_detail"], b["time_parsing_total_usd"], True
            )

        if b["self_learning_total_usd"] > 0:
            _ai_line(
                "Self-learning",
                b["self_learning_source"],
                b["self_learning_detail"],
                b["self_learning_total_usd"],
                True,
            )

        if b["other_ai_usd"] > 0:
            print(line(f"  {'Other AI costs':<46} = ${b['other_ai_usd']:.6f}"))
    print(sep())
    print(line(f"  {'Subtotal post-call':<46} = ${b['postcall_total_usd']:.6f}"))
    print(line())

    # Totals
    print(line("=" * (W - 4)))
    print(line(f"{'TOTAL COGS':<48} = ${b['total_cogs_usd']:.4f}"))
    print(line(f"{'REVENUE':<48} = ${b['revenue_usd']:.4f}"))
    print(sep())

    margin_icon = "[OK]" if b["margin_usd"] >= 0 else "[!!]"
    print(line(f"{margin_icon} {'MARGIN':<44} = ${b['margin_usd']:.4f}"))
    print(line(f"  {'MARGIN %':<46} = {b['margin_pct']:.1f}%"))
    print(line())

    if b["breakeven_eur_per_min"] > CUSTOMER_RATE_EUR_PER_MIN:
        print(
            line(
                f"[!!] BREAK-EVEN: EUR {b['breakeven_eur_per_min']:.2f}/min (current: EUR {CUSTOMER_RATE_EUR_PER_MIN}/min)"
            )
        )
    else:
        print(
            line(
                f"[OK] BREAK-EVEN: EUR {b['breakeven_eur_per_min']:.2f}/min (current: EUR {CUSTOMER_RATE_EUR_PER_MIN}/min)"
            )
        )
    print(line())

    # Twilio voice rates
    if twilio_rates:
        print(f"+{'=' * W}+")
        print(
            line(f"TWILIO VOICE RATES ({twilio_rates.get('country', 'N/A')}, {twilio_rates.get('price_unit', 'USD')})")
        )

        outbound = twilio_rates.get("outbound", {})
        # Show a few key prefixes
        for prefix in sorted(outbound)[:8]:
            rate = outbound[prefix]
            print(line(f"  {prefix:<20} ${rate['current_price']:.4f}/min (base: ${rate['base_price']:.4f})"))

        inbound = twilio_rates.get("inbound", {})
        for ntype, rate in inbound.items():
            print(line(f"  Inbound {ntype:<12} ${rate['current_price']:.4f}/min"))

    # Token breakdown
    print(f"+{'=' * W}+")
    print(line("TOKEN BREAKDOWN"))
    print(line(f"  Input text:   {input_text:>7,}  |  Output text:  {output_text:>7,}"))
    print(line(f"  Input audio:  {input_audio:>7,}  |  Output audio: {output_audio:>7,}"))
    print(line(f"  Cached text:  {cached_input_text:>7,}  |  Cached audio: {cached_input_audio:>7,}"))
    total_tokens = input_text + output_text + input_audio + output_audio
    print(line(f"  Total tokens: {total_tokens:>7,}"))

    # Cache hit ratios — key metric for prompt caching effectiveness.
    text_cache_pct = (cached_input_text / input_text * 100) if input_text > 0 else 0
    audio_cache_pct = (cached_input_audio / input_audio * 100) if input_audio > 0 else 0
    print(line(f"  Text cache hit rate:  {text_cache_pct:>5.1f}%  (10x cheaper when cached)"))
    print(line(f"  Audio cache hit rate: {audio_cache_pct:>5.1f}%"))

    # Cost per token (useful for comparing models)
    if total_tokens > 0:
        cost_per_1k = b["realtime_total_usd"] / total_tokens * 1000
        print(line(f"  Effective cost: ${cost_per_1k:.4f} per 1K tokens"))

    print(f"+{'=' * W}+")
    print()


# ---------------------------------------------------------------------------
# Multi-round statistics
# ---------------------------------------------------------------------------

# Metrics to aggregate across rounds
AGGREGATE_METRICS = [
    ("Duration (s)", "duration", ".0f"),
    ("Duration (min)", "duration_min", ".2f"),
    ("Realtime tokens ($)", "realtime_total_usd", ".4f"),
    ("  Text ($)", "realtime_text_usd", ".4f"),
    ("  Audio ($)", "realtime_audio_usd", ".4f"),
    ("Twilio voice ($)", "twilio_call_usd", ".4f"),
    ("Twilio total ($)", "twilio_total_usd", ".4f"),
    ("Post-call AI ($)", "postcall_total_usd", ".4f"),
    ("  Outcome ($)", "outcome_total_usd", ".6f"),
    ("  Sentiment ($)", "sentiment_total_usd", ".6f"),
    ("  Time parsing ($)", "time_parsing_total_usd", ".6f"),
    ("  Self-learning ($)", "self_learning_total_usd", ".6f"),
    ("TOTAL COGS ($)", "total_cogs_usd", ".4f"),
    ("Revenue ($)", "revenue_usd", ".4f"),
    ("Margin ($)", "margin_usd", ".4f"),
    ("Margin (%)", "margin_pct", ".1f"),
    ("Break-even (EUR/min)", "breakeven_eur_per_min", ".2f"),
]


def _safe_stdev(values: list[float]) -> float:
    """Return stdev if enough data points, else 0."""
    if len(values) < 2:
        return 0.0
    return statistics.stdev(values)


def print_round_summary_table(breakdowns: list[dict]) -> None:
    """Print a compact per-round summary table."""
    n = len(breakdowns)
    W = 80

    print(f"\n+{'=' * W}+")
    print(f"|{'PER-ROUND SUMMARY':^{W}}|")
    print(f"+{'=' * W}+")

    # Header
    header = f"  {'Round':<7}"
    header += f"{'Dur(s)':>7}"
    header += f"{'Realtime':>10}"
    header += f"{'Twilio':>9}"
    header += f"{'PostAI':>9}"
    header += f"{'COGS':>9}"
    header += f"{'Revenue':>9}"
    header += f"{'Margin':>9}"
    header += f"{'Margin%':>9}"
    print(f"|{header:<{W}}|")
    print(f"|  {'-' * (W - 4)}  |")

    for i, b in enumerate(breakdowns, 1):
        row = f"  {i:<7}"
        row += f"{b['duration']:>7d}"
        row += f"  ${b['realtime_total_usd']:>7.4f}"
        row += f"  ${b['twilio_call_usd']:>6.4f}"
        row += f"  ${b['postcall_total_usd']:>6.4f}"
        row += f"  ${b['total_cogs_usd']:>6.4f}"
        row += f"  ${b['revenue_usd']:>6.4f}"
        row += f"  ${b['margin_usd']:>6.4f}"
        row += f"  {b['margin_pct']:>6.1f}%"
        print(f"|{row:<{W}}|")

    print(f"+{'=' * W}+")
    print(f"|{f'  Completed {n} round(s)':<{W}}|")
    print(f"+{'=' * W}+")
    print()


def print_aggregate_statistics(breakdowns: list[dict]) -> None:
    """Print aggregate statistics across rounds."""
    n = len(breakdowns)
    if n < 2:
        return

    W = 80

    print(f"+{'=' * W}+")
    print(f"|{'AGGREGATE STATISTICS (' + str(n) + ' rounds)':^{W}}|")
    print(f"+{'=' * W}+")

    # Header
    header = f"  {'Metric':<24}{'Mean':>10}{'Median':>10}{'StdDev':>10}{'Min':>10}{'Max':>10}"
    print(f"|{header:<{W}}|")
    print(f"|  {'-' * (W - 4)}  |")

    for label, key, fmt in AGGREGATE_METRICS:
        values = [b[key] for b in breakdowns]
        mean = statistics.mean(values)
        median = statistics.median(values)
        stdev = _safe_stdev(values)
        vmin = min(values)
        vmax = max(values)

        # Format each value according to its fmt spec.
        # ``label`` and ``fmt`` are bound as default args so the closure captures
        # this iteration's values (ruff B023: don't close over loop variables).
        def _fmt(v: float, fmt: str = fmt, label: str = label) -> str:
            prefix = "$" if fmt.endswith("f") and "EUR" not in label and "%" not in label else ""
            if "EUR" in label:
                prefix = "E"
            if "%" in label:
                return f"{v:{fmt}}%"
            return f"{prefix}{v:{fmt}}"

        row = f"  {label:<24}{_fmt(mean):>10}{_fmt(median):>10}{_fmt(stdev):>10}{_fmt(vmin):>10}{_fmt(vmax):>10}"
        print(f"|{row:<{W}}|")

    print(f"+{'=' * W}+")

    # Confidence interval for margin (useful for business decisions)
    margins = [b["margin_usd"] for b in breakdowns]
    mean_margin = statistics.mean(margins)
    stdev_margin = _safe_stdev(margins)
    se = stdev_margin / math.sqrt(n) if n > 1 else 0
    ci_lo = mean_margin - 1.96 * se
    ci_hi = mean_margin + 1.96 * se

    print(f"|{'':^{W}}|")
    print(f"|{'  KEY FINDINGS':<{W}}|")
    print(f"|  {'-' * (W - 4)}  |")
    print(f"|{'  Mean margin: $' + f'{mean_margin:.4f}' + f' (95% CI: ${ci_lo:.4f} to ${ci_hi:.4f})':<{W}}|")

    profitable_rounds = sum(1 for b in breakdowns if b["margin_usd"] >= 0)
    print(f"|{'  Profitable rounds: ' + f'{profitable_rounds}/{n}' + f' ({profitable_rounds / n * 100:.0f}%)':<{W}}|")

    mean_breakeven = statistics.mean([b["breakeven_eur_per_min"] for b in breakdowns])
    print(
        f"|{'  Mean break-even rate: EUR ' + f'{mean_breakeven:.2f}/min (current: EUR {CUSTOMER_RATE_EUR_PER_MIN}/min)':<{W}}|"
    )

    mean_cogs = statistics.mean([b["total_cogs_usd"] for b in breakdowns])
    mean_dur = statistics.mean([b["duration_min"] for b in breakdowns])
    if mean_dur > 0:
        cogs_per_min = mean_cogs / mean_dur
        print(f"|{'  Mean COGS/min: $' + f'{cogs_per_min:.4f}':<{W}}|")

    print(f"|{'':^{W}}|")
    print(f"+{'=' * W}+")
    print()


# ---------------------------------------------------------------------------
# AI-to-AI call — setup, execute, teardown
# ---------------------------------------------------------------------------

DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"

# Production-realistic user prompt — no tool names, no voice rules copy.
# The prompt assembler prepends Core Voice Rules and Available Capabilities.
_RESTAURANT_PROMPT = """\
You are a friendly phone assistant for the restaurant «Золотой олень», \
a traditional Russian restaurant in Moscow.

Greet callers warmly and help them with questions about our menu, \
prices, opening hours, reservations, private events, catering, \
and how to find us.

If you are not sure about something, look it up rather than guessing. \
Never invent prices, hours, or policies — only share information \
you have confirmed.

If a caller has a complaint or a complex request you cannot handle, \
offer to connect them with a team member.

Be concise and natural. This is a phone call, so keep it brief."""

RESTAURANT_CONFIG = {
    "description": "Cost Profiling — restaurant with knowledge",
    "system_prompt": _RESTAURANT_PROMPT,
    "llm_model": "gpt-realtime-1.5",
    "voice": "alloy",
    "language": "en",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 120,
    "first_message": "«Золотой олень», good day! How can I help you?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}

CALLER_CONFIG = {
    "description": "Cost Profiling — caller asking knowledge questions + callback",
    "system_prompt": """You are a customer calling a restaurant to ask questions.
Ask exactly these questions, one at a time, waiting for the full answer:
1. "How much does the pork knuckle cost?"
2. "Are you open on Saturday and until when?"
After the second answer, say: "Great, I'd like to book a table. Can you call me back tomorrow at 2pm to confirm?"
Wait for the response, then thank them and invoke end_call.""",
    "llm_model": "gpt-realtime-1.5",
    "voice": "echo",
    "language": "en",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 120,
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}

# Negative scenario — frustrated caller who complains, triggers self-learning.
NEGATIVE_CALLER_CONFIG = {
    "description": "Cost Profiling — frustrated caller (negative scenario)",
    "system_prompt": """You are a very frustrated customer calling a restaurant.
You had a terrible experience last week — wrong order, 45 minutes wait, rude staff.
Express your frustration naturally, one point at a time, waiting for the response each time:
1. Start angry: "I was at your restaurant last Saturday and it was terrible. I waited 45 minutes for my food!"
2. After their response: "And when it finally came, it was the wrong order! I ordered a schnitzel but got some fish dish."
3. After their response: "Your waiter was also very rude when I complained. I want a refund or at least a voucher."
4. After their response: "I'm very disappointed. I used to be a regular. I want to speak to the manager."
5. After their response, regardless of what they say: "Fine. I'll think about it." Then invoke end_call.
Sound genuinely upset throughout — raise your voice, sigh, express disappointment.""",
    "llm_model": "gpt-realtime-1.5",
    "voice": "echo",
    "language": "en",
    "temperature": 0.8,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 180,
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}

# Restaurant config with self-learning enabled for negative scenario.
RESTAURANT_SELF_IMPROVE_CONFIG = {
    **RESTAURANT_CONFIG,
    "self_improve_enabled": True,
}


def setup_assistants(
    base_url: str,
    auth_headers: dict,
    model: str,
    *,
    variant_label: str = "",
    scenario: str = "positive",
) -> tuple[str, str, str, str, str | None]:
    """Create assistants, upload knowledge, assign phone.

    Args:
        scenario: "positive" for normal booking call, "negative" for frustrated caller.

    Returns (restaurant_id, caller_id, phone_id, phone_number, prev_assistant).
    """
    if not DOC_PATH.exists():
        print(f"  Knowledge document not found: {DOC_PATH}")
        sys.exit(1)

    doc_id = upload_knowledge_document(base_url, auth_headers, DOC_PATH)
    wait_for_processing(base_url, auth_headers, doc_id)

    suffix = f" {variant_label}" if variant_label else ""

    print()
    restaurant_config = dict(RESTAURANT_SELF_IMPROVE_CONFIG if scenario == "negative" else RESTAURANT_CONFIG)
    restaurant_config["llm_model"] = model
    restaurant_id = get_or_create_assistant_by_name(
        base_url, auth_headers, f"{ASSISTANT_NAME_PREFIX} - Restaurant{suffix}", restaurant_config
    )
    link_document_to_assistant(base_url, auth_headers, restaurant_id, doc_id)

    phone_id, phone_number, prev_assistant = assign_phone_to_assistant(base_url, auth_headers, restaurant_id)

    print()
    caller_config = dict(NEGATIVE_CALLER_CONFIG if scenario == "negative" else CALLER_CONFIG)
    caller_config["llm_model"] = model
    caller_id = get_or_create_assistant_by_name(
        base_url, auth_headers, f"{ASSISTANT_NAME_PREFIX} - Caller{suffix}", caller_config
    )

    return restaurant_id, caller_id, phone_id, phone_number, prev_assistant


def execute_round(
    base_url: str,
    auth_headers: dict,
    twilio_client,
    caller_id: str,
    phone_number: str,
    model: str,
    monthly_calls: int,
    db_url: str,
    round_num: int,
    total_rounds: int,
) -> list[dict]:
    """Dial one AI-to-AI call and collect cost data for both legs."""
    label = f"[Round {round_num}/{total_rounds}] " if total_rounds > 1 else ""
    print(f"\n{'=' * 60}")
    print(f"  {label}Calling {phone_number} (AI-to-AI)...")
    print(f"{'=' * 60}")

    try:
        response = httpx.post(
            f"{base_url}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": phone_number, "assistant_id": caller_id},
            timeout=15,
        )
    except Exception as e:
        print(f"  Request error: {e}")
        return []

    if response.status_code != 200:
        print(f"  Failed to queue call: {response.status_code} - {response.text}")
        return []

    outbound_call_id = response.json().get("call_id")
    print(f"  Call queued: {outbound_call_id}")

    print("-" * 60)
    success, _ = monitor_call(base_url, auth_headers, outbound_call_id, timeout=180, on_message=default_message_printer)
    print("-" * 60)
    if not success:
        print("  Call did not complete successfully -- collecting available data")

    print("\n  Waiting for post-call processing (10s)...")
    time.sleep(10)

    # Collect cost data for both legs.
    breakdowns: list[dict] = []

    outbound_bd = collect_round_data(
        base_url, auth_headers, twilio_client, outbound_call_id, model, monthly_calls, db_url
    )
    if outbound_bd:
        outbound_bd["leg"] = "outbound (caller)"
        breakdowns.append(outbound_bd)

    time.sleep(3)
    inbound_call = find_inbound_call(base_url, auth_headers, outbound_call_id)
    if inbound_call:
        inbound_id = inbound_call["id"]
        print(f"\n  Found inbound leg: {inbound_id}")
        inbound_bd = collect_round_data(base_url, auth_headers, twilio_client, inbound_id, model, monthly_calls, db_url)
        if inbound_bd:
            inbound_bd["leg"] = "inbound (restaurant)"
            breakdowns.append(inbound_bd)
    else:
        print("\n  Could not find inbound call leg")

    return breakdowns


def restore_phone(base_url: str, auth_headers: dict, phone_id: str, prev_assistant: str | None) -> None:
    """Restore phone number to its previous assistant."""
    if not prev_assistant:
        return
    print("\n  Restoring phone to previous assistant...")
    try:
        httpx.patch(
            f"{base_url}/api/phone-numbers/{phone_id}",
            headers=auth_headers,
            json={"assistant_id": prev_assistant},
            timeout=10,
        )
        print("  Phone restored")
    except Exception as e:
        print(f"  Could not restore phone: {e}")


# ---------------------------------------------------------------------------
# Variant runner
# ---------------------------------------------------------------------------


def _run_variant(
    base_url: str,
    auth_headers: dict,
    twilio_client,
    twilio_rates: dict | None,
    model: str,
    rounds: int,
    scenario: str,
    delay: int,
    monthly_calls: int,
    db_url: str,
    *,
    variant_label: str = "",
) -> list[dict]:
    """Run N rounds for a single variant, print reports, return breakdowns."""
    header = f"VARIANT {variant_label}" if variant_label else "PROFILING RUN"
    print(f"\n{'#' * 70}")
    print(f"  {header}")
    print(f"{'#' * 70}")

    _restaurant_id, caller_id, phone_id, phone_number, prev_assistant = setup_assistants(
        base_url,
        auth_headers,
        model,
        variant_label=variant_label,
        scenario=scenario,
    )

    all_breakdowns: list[dict] = []

    try:
        for round_num in range(1, rounds + 1):
            round_bds = execute_round(
                base_url,
                auth_headers,
                twilio_client,
                caller_id,
                phone_number,
                model,
                monthly_calls,
                db_url,
                round_num,
                rounds,
            )
            all_breakdowns.extend(round_bds)

            if round_bds:
                inbound = next((b for b in round_bds if "inbound" in b.get("leg", "")), None)
                if inbound:
                    print(
                        f"\n  Round {round_num}: COGS=${inbound['total_cogs_usd']:.4f}"
                        f"  Margin=${inbound['margin_usd']:.4f}"
                    )

            if round_num < rounds:
                print(f"\n  Waiting {delay}s before next round...")
                time.sleep(delay)
    finally:
        restore_phone(base_url, auth_headers, phone_id, prev_assistant)

    # Print individual reports.
    for i, b in enumerate(all_breakdowns):
        leg = b.get("leg", "")
        tag = f" [{variant_label}]" if variant_label else ""
        if leg:
            print(f"\n  --- {leg}{tag} ---")
        print_cost_report(b, twilio_rates if i == 0 else None)

    return all_breakdowns


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Per-call cost profiling (AI-to-AI knowledge call)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  python check_cost_profiling.py
  python check_cost_profiling.py --rounds 5
  python check_cost_profiling.py --skip-call --call-id <uuid>
""",
    )
    parser.add_argument("--rounds", type=int, default=1, help="Number of call rounds (default: 1)")
    parser.add_argument(
        "--delay",
        type=int,
        default=DEFAULT_ROUND_DELAY,
        help=f"Delay between rounds in seconds (default: {DEFAULT_ROUND_DELAY})",
    )
    parser.add_argument("--model", default="gpt-realtime-1.5", help="Realtime model")
    parser.add_argument(
        "--scenario",
        choices=["positive", "negative", "both"],
        default="both",
        help="Call scenario: positive (booking), negative (complaint), or both (default)",
    )
    parser.add_argument("--skip-call", action="store_true", help="Skip making a call")
    parser.add_argument("--call-id", help="Existing call ID to analyze (with --skip-call)")
    parser.add_argument(
        "--monthly-calls",
        type=int,
        default=DEFAULT_MONTHLY_CALLS,
        help="Monthly call volume for amortizing fixed costs",
    )
    parser.add_argument(
        "--db-url",
        default=os.environ.get("DATABASE_URL", DEFAULT_DB_URL),
        help="Database URL (default: DATABASE_URL env or localhost)",
    )
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    args = parser.parse_args()

    db_url = args.db_url
    if "psycopg2" in db_url:
        db_url = db_url.replace("psycopg2", "asyncpg")

    print("  Call Cost Profiling")
    print("=" * 60)
    if not args.skip_call:
        print(f"  Rounds:  {args.rounds}")
        print(f"  Model:   {args.model}")
        print(f"  Scenario: {args.scenario}")
    print()

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password
    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)

    twilio_client = get_twilio_client()
    twilio_rates = fetch_twilio_voice_pricing(twilio_client)

    print("  Prompt:  production-realistic (no tool names, prompt assembler handles rules)")

    if args.skip_call:
        if not args.call_id:
            print("  --skip-call requires --call-id")
            sys.exit(1)

        print(f"\n  Analyzing existing call: {args.call_id}")
        breakdown = collect_round_data(
            API_BASE_URL, auth_headers, twilio_client, args.call_id, args.model, args.monthly_calls, db_url
        )
        if not breakdown:
            print("  Could not compute cost breakdown")
            sys.exit(1)
        print_cost_report(breakdown, twilio_rates)
        sys.exit(0)

    # Determine which scenarios to run.
    scenarios = (
        [("positive", "Booking (positive)"), ("negative", "Complaint (negative)")]
        if args.scenario == "both"
        else [(args.scenario, args.scenario.capitalize())]
    )

    all_breakdowns: list[dict] = []

    for scenario_key, scenario_label in scenarios:
        print(f"\n  Scenario: {scenario_label}")
        bds = _run_variant(
            API_BASE_URL,
            auth_headers,
            twilio_client,
            twilio_rates,
            args.model,
            args.rounds,
            scenario_key,
            args.delay,
            args.monthly_calls,
            db_url,
            variant_label=scenario_label,
        )
        all_breakdowns.extend(bds)

        if len(scenarios) > 1 and scenario_key != scenarios[-1][0]:
            print(f"\n  Waiting {args.delay}s before next scenario...")
            time.sleep(args.delay)

    if not all_breakdowns:
        print("\n  No cost data collected!")
        sys.exit(1)

    # Aggregate stats on inbound legs only.
    inbound_bds = [b for b in all_breakdowns if "inbound" in b.get("leg", "")]
    if not inbound_bds:
        inbound_bds = all_breakdowns

    if len(inbound_bds) > 1:
        print_round_summary_table(inbound_bds)
        print_aggregate_statistics(inbound_bds)

    mean_margin = statistics.mean([b["margin_usd"] for b in inbound_bds])
    sys.exit(0 if mean_margin >= 0 else 1)


if __name__ == "__main__":
    main()
