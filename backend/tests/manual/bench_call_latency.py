"""Voice call turn-around latency benchmark.

Measures real voice pipeline latency using the monotonic-clock-based
TurnLatencyTracker embedded in the call handler.  Each "turn" captures:

  pipeline_ms = last Twilio media frame → first AI audio sent to Twilio
  frame_gap   = last media frame → OpenAI fires speech_stopped
  inference_ms= speech_stopped → first response audio delta

Two scenarios are tested:
  A. "No tools" — simple Q&A with no knowledge search
  B. "With tools" — Q&A that triggers knowledge base search

Uses AI-to-AI loopback calls (caller assistant dials restaurant assistant)
then pulls the precise TurnLatencyTracker summary from the DB cost_details
JSON column.

Usage:
    # Default: 10 rounds per scenario, gpt-realtime-1.5
    python bench_call_latency.py

    # Quick test
    python bench_call_latency.py --rounds 3

    # Custom
    python bench_call_latency.py --model gemini-3.1-flash-live-preview --rounds 5

    # Compare all realtime models
    python bench_call_latency.py --models gpt-realtime-1.5 gemini-3.1-flash-live

    # Compare VAD modes (requires vad_mode field on assistant model)
    python bench_call_latency.py --vad-mode low medium high --rounds 5

Requires:
    - Running backend (make up)
    - Twilio credentials in environment
    - Database accessible (port 5432 mapped)
"""

import argparse
import contextlib
import math
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from _helper import (
    DEFAULT_DB_URL,
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    fetch_cost_details_from_db,
    get_auth_headers,
    get_or_create_assistant_by_name,
    link_document_to_assistant,
    monitor_call,
    upload_knowledge_document,
    wait_for_processing,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME_PREFIX = "Latency Bench"
DEFAULT_MODELS = ["gpt-realtime-1.5"]
DEFAULT_ROUNDS = 10

# Competitor benchmark thresholds (milliseconds).
THRESHOLD_EXCELLENT = 500  # <500ms = competitive with best in class
THRESHOLD_GOOD = 800  # <800ms = good for production
THRESHOLD_ACCEPTABLE = 1200  # <1200ms = acceptable, noticeable delay
# >1200ms = poor, clearly noticeable lag

# Estimated network overhead range (ms) for user-perceived latency.
# Covers: Twilio inbound (carrier → Twilio → our server via WebSocket),
# Twilio outbound (server → Twilio → carrier), audio buffering.
# Conservative estimate based on Twilio's published SLA and typical carrier latency.
NETWORK_OVERHEAD_RANGE = (100, 200)

# Knowledge document used for "with tools" scenario.
DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"

# ---------------------------------------------------------------------------
# Scenario configs
# ---------------------------------------------------------------------------

# Scenario A: No tools — pure conversation, isolates LLM + TTS latency.
NO_TOOLS_RESTAURANT = {
    "description": "Latency Bench — без инструментов, ресторан",
    "system_prompt": (
        "Вы — голосовой ассистент ресторана. "
        "Отвечайте на все вопросы по памяти — НЕ используйте инструменты. "
        "Ресторан работает с понедельника по субботу с 11:30 до 23:00, воскресенье — выходной. "
        "Рулька стоит 1490 рублей. Шницель из телятины — 1690 рублей. "
        "Отвечайте кратко и естественно."
    ),
    "voice": "marin",
    "language": "ru",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 90,
    "first_message": "Здравствуйте, ресторан слушает! Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}

NO_TOOLS_CALLER = {
    "description": "Latency Bench — без инструментов, клиент",
    "system_prompt": (
        "Вы — клиент, звонящий в ресторан. "
        "Задайте ровно эти вопросы, по одному, дожидаясь ответа на каждый:\n"
        "1. «Сколько стоит рулька?»\n"
        "2. «Вы открыты в субботу?»\n"
        "3. «Во сколько вы закрываетесь в субботу?»\n"
        "После третьего ответа поблагодарите и вызовите end_call."
    ),
    "voice": "cedar",
    "language": "ru",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 90,
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}

# Scenario B: With tools — triggers knowledge search, measures tool overhead.
# NOTE: This prompt intentionally avoids mentioning tool names.
# The prompt assembler adds Available Capabilities (including search_knowledge).
# This mirrors production behavior where users don't know internal tool names.
WITH_TOOLS_RESTAURANT = {
    "description": "Latency Bench — с инструментами, ресторан",
    "system_prompt": (
        "Вы — дружелюбный голосовой ассистент ресторана «Золотой олень», "
        "традиционного русского ресторана в Москве. "
        "Помогайте клиентам с вопросами о меню, ценах, часах работы, "
        "событиях и бронировании. "
        "Если вы в чём-то не уверены — ищите в базе знаний, а не угадывайте. "
        "Никогда не выдумывайте — отвечайте только тем, что подтверждено. "
        "Отвечайте кратко и естественно."
    ),
    "voice": "marin",
    "language": "ru",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 120,
    "first_message": "«Золотой олень», добрый день! Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}

WITH_TOOLS_CALLER = {
    "description": "Latency Bench — с инструментами, клиент",
    "system_prompt": (
        "Вы — клиент, звонящий в ресторан. "
        "Задайте ровно эти вопросы, по одному, дожидаясь ответа на каждый:\n"
        "1. «Сколько стоит рулька?»\n"
        "2. «Какие у вас часы работы в субботу?»\n"
        "3. «Есть ли на этой неделе какие-то особые мероприятия?»\n"
        "После третьего ответа поблагодарите и вызовите end_call."
    ),
    "voice": "cedar",
    "language": "ru",
    "temperature": 0.7,
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 120,
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def find_inbound_call(base_url: str, auth_headers: dict, outbound_call_id: str) -> dict | None:
    """Find the inbound call leg created when an outbound call connected."""
    response = httpx.get(
        f"{base_url}/api/calls?page_size=10&sort_by=created_at&sort_order=desc",
        headers=auth_headers,
        timeout=10,
    )
    if response.status_code != 200:
        return None
    for call in response.json().get("items", []):
        if call["id"] == outbound_call_id:
            continue
        if call.get("direction") == "incoming":
            return call
    return None


def extract_turn_latency(call_id: str, db_url: str) -> dict | None:
    """Extract TurnLatencyTracker summary from DB cost_details."""
    cost_details = fetch_cost_details_from_db(call_id, db_url, max_retries=15)
    if not cost_details:
        return None
    return cost_details.get("turn_latency")


def pctl(values: list[float], p: float) -> float:
    """Compute the p-th percentile (0-100) of a list."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def ci95(values: list[float]) -> tuple[float, float]:
    """95% confidence interval on the mean (t-distribution for small N)."""
    n = len(values)
    if n < 2:
        m = values[0] if values else 0.0
        return m, m
    m = statistics.mean(values)
    se = statistics.stdev(values) / math.sqrt(n)
    # t-value approximation for 95% CI with n-1 degrees of freedom.
    t_values = {
        2: 12.71,
        3: 4.30,
        4: 3.18,
        5: 2.78,
        6: 2.57,
        7: 2.45,
        8: 2.36,
        9: 2.31,
        10: 2.26,
    }
    t = t_values.get(
        n,
        2.26 if n <= 15 else 2.09 if n <= 20 else 2.0 if n <= 30 else 1.96,
    )
    return m - t * se, m + t * se


def grade_latency(ms: float) -> str:
    """Return a letter grade for a latency value."""
    if ms <= THRESHOLD_EXCELLENT:
        return "A  (< 500ms — competitive)"
    elif ms <= THRESHOLD_GOOD:
        return "B  (< 800ms — good)"
    elif ms <= THRESHOLD_ACCEPTABLE:
        return "C  (< 1200ms — acceptable)"
    else:
        return "D  (> 1200ms — poor)"


# ---------------------------------------------------------------------------
# Run a single scenario round
# ---------------------------------------------------------------------------


def run_round(
    base_url: str,
    auth_headers: dict,
    restaurant_id: str,
    caller_id: str,
    phone_number: str,
    round_num: int,
    total_rounds: int,
    db_url: str,
) -> dict | None:
    """Execute one AI-to-AI call and return turn latency data."""
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    label = f"[Round {round_num}/{total_rounds}]" if total_rounds > 1 else ""
    print(f"\n  {label} {ts} Dialling {phone_number}...")

    try:
        response = httpx.post(
            f"{base_url}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": phone_number, "assistant_id": caller_id},
            timeout=15,
        )
    except Exception as e:
        print(f"  Request error: {e}")
        return None

    if response.status_code != 200:
        print(f"  Failed: {response.status_code} - {response.text}")
        return None

    outbound_call_id = response.json().get("call_id")
    print(f"  Call queued: {outbound_call_id}")

    # Monitor call.
    print("-" * 60)
    success, _ = monitor_call(
        base_url,
        auth_headers,
        outbound_call_id,
        timeout=180,
        on_message=default_message_printer,
    )
    print("-" * 60)

    if not success:
        print("  Call did not complete — collecting available data")

    # Wait for post-call processing.
    print("  Waiting for post-call processing (12s)...")
    time.sleep(12)

    # Find inbound leg (restaurant side — production-representative).
    inbound_call = find_inbound_call(base_url, auth_headers, outbound_call_id)
    if not inbound_call:
        print("  Could not find inbound leg — using outbound")
        target_call_id = outbound_call_id
    else:
        target_call_id = inbound_call["id"]
        print(f"  Inbound leg: {target_call_id}")

    # Extract turn latency from DB.
    latency = extract_turn_latency(target_call_id, db_url)
    if not latency or latency.get("turn_count", 0) == 0:
        print("  WARNING: No turn latency data available")
        return None

    n = latency["turn_count"]
    pipeline = latency.get("pipeline", {})
    inference = latency.get("inference", {})
    vad = latency.get("vad", {})
    tool_timings = latency.get("tool_timings", {})

    # Print per-turn detail.
    p_vals = pipeline.get("values_ms", [])
    i_vals = inference.get("values_ms", [])
    v_vals = vad.get("values_ms", [])

    print(f"\n  ⏱️  Turn Latency ({n} turns):")
    print(f"  {'Turn':<6} {'Pipeline':>10} {'Frame Gap':>10} {'Inference':>10}")
    print(f"  {'─' * 40}")
    for t in range(n):
        p = p_vals[t] if t < len(p_vals) else 0
        v = v_vals[t] if t < len(v_vals) else 0
        i = i_vals[t] if t < len(i_vals) else 0
        cold = " ←cold" if t == 0 else ""
        print(f"  {t:<6} {p:>9.1f}ms {v:>9.1f}ms {i:>9.1f}ms{cold}")
    print(f"  {'─' * 40}")
    print(
        f"  Median {pipeline.get('median', 0):>9.1f}ms"
        f" {vad.get('median', 0):>9.1f}ms"
        f" {inference.get('median', 0):>9.1f}ms"
    )

    # Print tool timing breakdown if available.
    if tool_timings:
        print("\n  🔧 Tool Timings:")
        for turn_idx_str, timing in sorted(tool_timings.items(), key=lambda x: int(x[0])):
            turn_idx = int(turn_idx_str)
            total = timing.get("total_ms", 0)
            emb = timing.get("embedding_ms")
            qdr = timing.get("qdrant_ms")
            search_total = timing.get("search_total_ms")
            parts = [f"total={total:.0f}ms"]
            if emb is not None:
                parts.append(f"embedding={emb:.0f}ms")
            if qdr is not None:
                parts.append(f"qdrant={qdr:.0f}ms")
            if search_total is not None:
                overhead = total - search_total if search_total else 0
                parts.append(f"overhead={overhead:.0f}ms")
            print(f"    Turn {turn_idx}: {', '.join(parts)}")

    return {
        "call_id": target_call_id,
        "turn_count": n,
        "pipeline_values": p_vals,
        "inference_values": i_vals,
        "vad_values": v_vals,
        "pipeline_stats": pipeline,
        "inference_stats": inference,
        "vad_stats": vad,
        "tool_timings": tool_timings,
        "timestamp": ts,
    }


# ---------------------------------------------------------------------------
# Run a full scenario (N rounds)
# ---------------------------------------------------------------------------


def run_scenario(
    base_url: str,
    auth_headers: dict,
    scenario_name: str,
    restaurant_config: dict,
    caller_config: dict,
    model: str,
    rounds: int,
    db_url: str,
    doc_id: str | None = None,
) -> list[dict]:
    """Run N rounds for a scenario. Returns list of per-round results."""
    print(f"\n{'=' * 70}")
    print(f"  SCENARIO: {scenario_name} | MODEL: {model}")
    print(f"{'=' * 70}")

    # Create assistants.
    restaurant_config = dict(restaurant_config)
    restaurant_config["llm_model"] = model
    restaurant_id = get_or_create_assistant_by_name(
        base_url,
        auth_headers,
        f"{ASSISTANT_NAME_PREFIX} - {scenario_name} Restaurant ({model})",
        restaurant_config,
    )

    if doc_id:
        link_document_to_assistant(base_url, auth_headers, restaurant_id, doc_id)

    phone_id, phone_number, prev_assistant = assign_phone_to_assistant(base_url, auth_headers, restaurant_id)

    caller_config = dict(caller_config)
    caller_config["llm_model"] = model
    caller_id = get_or_create_assistant_by_name(
        base_url,
        auth_headers,
        f"{ASSISTANT_NAME_PREFIX} - {scenario_name} Caller ({model})",
        caller_config,
    )

    results = []
    try:
        for r in range(1, rounds + 1):
            auth_headers.refresh_if_needed()
            result = run_round(
                base_url,
                auth_headers,
                restaurant_id,
                caller_id,
                phone_number,
                r,
                rounds,
                db_url,
            )
            if result:
                result["scenario"] = scenario_name
                result["model"] = model
                results.append(result)

            if r < rounds:
                print("\n  Waiting 10s before next round...")
                time.sleep(10)
    finally:
        # Restore phone.
        if prev_assistant:
            with contextlib.suppress(Exception):
                httpx.patch(
                    f"{base_url}/api/phone-numbers/{phone_id}",
                    headers=auth_headers,
                    json={"assistant_id": prev_assistant},
                    timeout=10,
                )

    return results


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

W = 96


def _hline(char="="):
    return f"+{char * W}+"


def _row(text):
    return f"|  {text:<{W - 2}}|"


def print_methodology():
    """Print methodology disclosure at the top of the report."""
    print(f"\n{_hline()}")
    print(f"|{'METHODOLOGY':^{W}}|")
    print(_hline("-"))
    print(_row(""))
    print(_row("What is measured (server-side, monotonic clock):"))
    print(_row("  • pipeline_ms:  last Twilio media frame → first AI audio sent back to Twilio"))
    print(_row("  • frame_gap:    last media frame → OpenAI speech_stopped event (20ms frame granularity)"))
    print(_row("  • inference_ms: speech_stopped → first response audio delta (LLM + TTS)"))
    print(_row(""))
    print(_row("What is NOT measured (estimated):"))
    print(_row(f"  • Network overhead: ~{NETWORK_OVERHEAD_RANGE[0]}–{NETWORK_OVERHEAD_RANGE[1]}ms"))
    print(_row("    (Twilio inbound + outbound + carrier + audio buffer + jitter)"))
    print(_row("  • User-perceived latency ≈ pipeline_ms + network overhead"))
    print(_row(""))
    print(_row("Environment:"))
    print(_row("  • AI-to-AI loopback calls via Twilio (not human callers)"))
    print(_row("  • Backend and Twilio in same region"))
    print(_row("  • Frame Gap reflects 20ms PCM frame timing, not true VAD processing time"))
    print(_row(""))
    print(_row("Caveats:"))
    print(_row("  • Turn 0 (cold start) typically has higher latency — reported separately"))
    print(_row("  • Network jitter, Twilio load, and OpenAI capacity affect results"))
    print(_row("  • AI callers may not perfectly replicate human speech patterns"))
    print(_row("  • Tool timings include DB connection pool overhead"))
    print(_row(""))
    print(_hline("-"))


def print_latency_report(
    all_results: dict[str, dict[str, list[dict]]],
) -> None:
    """Print comprehensive latency report.

    all_results: {model: {scenario: [round_data, ...]}}
    """
    print_methodology()

    print(f"\n{_hline()}")
    print(f"|{'VOICE CALL LATENCY BENCHMARK':^{W}}|")
    print(_hline())

    for model, scenarios in all_results.items():
        print(f"|{'':^{W}}|")
        print(_row(f"MODEL: {model}"))
        print(_row("-" * (W - 4)))

        for scenario, rounds in scenarios.items():
            if not rounds:
                print(_row(f"  {scenario}: NO DATA"))
                continue

            # Aggregate all turn values across rounds.
            all_pipeline: list[float] = []
            all_inference: list[float] = []
            all_vad: list[float] = []
            cold_pipeline: list[float] = []  # turn 0 only
            warm_pipeline: list[float] = []  # turn 1+
            all_tool_timings: list[dict] = []

            for r in rounds:
                p_vals = r["pipeline_values"]
                i_vals = r["inference_values"]
                v_vals = r["vad_values"]
                all_pipeline.extend(p_vals)
                all_inference.extend(i_vals)
                all_vad.extend(v_vals)

                # Cold/warm split.
                if p_vals:
                    cold_pipeline.append(p_vals[0])
                    warm_pipeline.extend(p_vals[1:])

                # Collect tool timings.
                all_tool_timings.extend(r.get("tool_timings", {}).values())

            total_turns = len(all_pipeline)
            n_rounds = len(rounds)

            print(_row(f"  {scenario} ({n_rounds} rounds, {total_turns} turns total)"))
            print(_row(""))

            # Pipeline latency breakdown.
            print(_row(f"  {'':20} {'Pipeline':>10} {'Frame Gap':>10} {'Inference':>10}"))
            print(_row(f"  {'':20} {'─' * 10} {'─' * 10} {'─' * 10}"))

            def _stat_row(label, p_vals, v_vals, i_vals, fn):
                p = fn(p_vals) if p_vals else 0
                v = fn(v_vals) if v_vals else 0
                i = fn(i_vals) if i_vals else 0
                print(_row(f"  {label:<20} {p:>9.0f}ms {v:>9.0f}ms {i:>9.0f}ms"))

            _stat_row("Min", all_pipeline, all_vad, all_inference, min)
            _stat_row(
                "P25",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 25),
            )
            _stat_row(
                "Median (P50)",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 50),
            )
            _stat_row(
                "Mean",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: statistics.mean(v),
            )
            _stat_row(
                "P75",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 75),
            )
            _stat_row(
                "P90",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 90),
            )
            _stat_row(
                "P95",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 95),
            )
            _stat_row(
                "P99",
                all_pipeline,
                all_vad,
                all_inference,
                lambda v: pctl(v, 99),
            )
            _stat_row("Max", all_pipeline, all_vad, all_inference, max)

            if len(all_pipeline) >= 2:
                std = statistics.stdev(all_pipeline)
                print(_row(f"  {'Std Dev':<20} {std:>9.0f}ms"))

            # 95% CI on mean.
            if len(all_pipeline) >= 2:
                ci_lo, ci_hi = ci95(all_pipeline)
                print(_row(f"  {'95% CI (mean)':<20} [{ci_lo:>.0f}ms, {ci_hi:>.0f}ms]"))

            print(_row(""))

            # Cold-start vs warm split.
            print(_row("  COLD START (Turn 0) vs WARM (Turn 1+):"))
            if cold_pipeline:
                cold_med = pctl(cold_pipeline, 50)
                print(_row(f"    Cold start (n={len(cold_pipeline)}):  median={cold_med:.0f}ms"))
            if warm_pipeline:
                warm_med = pctl(warm_pipeline, 50)
                warm_p95 = pctl(warm_pipeline, 95)
                print(_row(f"    Warm turns (n={len(warm_pipeline)}):  median={warm_med:.0f}ms  P95={warm_p95:.0f}ms"))
            print(_row(""))

            # Perceived latency estimate.
            median_pipeline = pctl(all_pipeline, 50)
            perceived_lo = median_pipeline + NETWORK_OVERHEAD_RANGE[0]
            perceived_hi = median_pipeline + NETWORK_OVERHEAD_RANGE[1]
            print(_row("  PERCEIVED LATENCY (estimated):"))
            print(
                _row(
                    f"    Server pipeline median: {median_pipeline:.0f}ms"
                    f"  + network ~{NETWORK_OVERHEAD_RANGE[0]}–{NETWORK_OVERHEAD_RANGE[1]}ms"
                    f"  ≈ {perceived_lo:.0f}–{perceived_hi:.0f}ms"
                )
            )
            print(_row(""))

            # Grade.
            p95_pipeline = pctl(all_pipeline, 95)

            print(_row(f"  Median grade:  {grade_latency(median_pipeline)}"))
            print(_row(f"  P95 grade:     {grade_latency(p95_pipeline)}"))
            print(_row(""))

            # Tool timing breakdown.
            if all_tool_timings:
                print(_row("  TOOL TIMING BREAKDOWN (search_knowledge):"))
                totals = [t.get("total_ms", 0) for t in all_tool_timings if t.get("total_ms")]
                embs = [t.get("embedding_ms", 0) for t in all_tool_timings if t.get("embedding_ms") is not None]
                qdrs = [t.get("qdrant_ms", 0) for t in all_tool_timings if t.get("qdrant_ms") is not None]
                overheads = [
                    t["total_ms"] - t["search_total_ms"]
                    for t in all_tool_timings
                    if t.get("total_ms") and t.get("search_total_ms") is not None
                ]

                if totals:
                    print(_row(f"    Total (n={len(totals)}):     median={pctl(totals, 50):.0f}ms"))
                if embs:
                    print(_row(f"    Embedding:              median={pctl(embs, 50):.0f}ms"))
                if qdrs:
                    print(_row(f"    Qdrant:                 median={pctl(qdrs, 50):.0f}ms"))
                if overheads:
                    print(_row(f"    Overhead (DB/billing):  median={pctl(overheads, 50):.0f}ms"))
                print(_row(""))

    # Cross-scenario comparison (if both scenarios ran).
    print(_hline())
    print(f"|{'TOOL OVERHEAD ANALYSIS':^{W}}|")
    print(_hline())

    for model, scenarios in all_results.items():
        no_tools = scenarios.get("No Tools", [])
        with_tools = scenarios.get("With Tools", [])

        if not no_tools or not with_tools:
            print(_row(f"  {model}: Need both scenarios for comparison"))
            continue

        nt_pipeline: list[float] = []
        wt_pipeline: list[float] = []
        nt_inference: list[float] = []
        wt_inference: list[float] = []
        for r in no_tools:
            nt_pipeline.extend(r["pipeline_values"])
            nt_inference.extend(r["inference_values"])
        for r in with_tools:
            wt_pipeline.extend(r["pipeline_values"])
            wt_inference.extend(r["inference_values"])

        nt_median = pctl(nt_pipeline, 50)
        wt_median = pctl(wt_pipeline, 50)
        nt_p95 = pctl(nt_pipeline, 95)
        wt_p95 = pctl(wt_pipeline, 95)
        nt_inf_med = pctl(nt_inference, 50)
        wt_inf_med = pctl(wt_inference, 50)

        overhead_median = wt_median - nt_median
        overhead_p95 = wt_p95 - nt_p95
        overhead_inference = wt_inf_med - nt_inf_med

        print(_row(f"  {model}:"))
        print(
            _row(
                f"    Pipeline median:  No Tools={nt_median:.0f}ms"
                f"  With Tools={wt_median:.0f}ms"
                f"  Δ={overhead_median:+.0f}ms"
            )
        )
        print(
            _row(f"    Pipeline P95:     No Tools={nt_p95:.0f}ms  With Tools={wt_p95:.0f}ms  Δ={overhead_p95:+.0f}ms")
        )
        print(
            _row(
                f"    Inference median: No Tools={nt_inf_med:.0f}ms"
                f"  With Tools={wt_inf_med:.0f}ms"
                f"  Δ={overhead_inference:+.0f}ms"
            )
        )
        print(_row(""))

    # Competitive benchmark.
    print(_hline())
    print(f"|{'COMPETITIVE BENCHMARK':^{W}}|")
    print(_hline())
    print(_row("  Thresholds:  A = <500ms (best-in-class)  B = <800ms  C = <1200ms  D = >1200ms"))
    print(_row("  Competitors: Synthflow ~600ms, Bland AI ~500ms, Vapi ~800ms (claimed)"))
    print(_row("  NOTE: Competitor figures are self-reported and may use different methodology"))
    print(_row(""))

    for model, scenarios in all_results.items():
        for scenario, rounds in scenarios.items():
            if not rounds:
                continue
            all_pipeline: list[float] = []
            for r in rounds:
                all_pipeline.extend(r["pipeline_values"])
            if not all_pipeline:
                continue

            med = pctl(all_pipeline, 50)
            p95 = pctl(all_pipeline, 95)
            print(_row(f"  {model} / {scenario}:"))
            print(_row(f"    Median: {med:.0f}ms  → {grade_latency(med)}"))
            print(_row(f"    P95:    {p95:.0f}ms  → {grade_latency(p95)}"))

    print(_row(""))

    # Sub-1-second claim validation.
    print(_hline())
    print(f"|{'SUB-1-SECOND CLAIM VALIDATION':^{W}}|")
    print(_hline())

    for model, scenarios in all_results.items():
        for scenario, rounds in scenarios.items():
            if not rounds:
                continue
            all_pipeline = []
            for r in rounds:
                all_pipeline.extend(r["pipeline_values"])
            if not all_pipeline:
                continue

            under_1s = sum(1 for v in all_pipeline if v < 1000)
            total = len(all_pipeline)
            pct_under = under_1s / total * 100

            med = pctl(all_pipeline, 50)
            p95 = pctl(all_pipeline, 95)

            if pct_under >= 90:
                status = "✅ CLAIM VALID"
            elif pct_under >= 70:
                status = "⚠️  CLAIM WEAK"
            else:
                status = "❌ CLAIM INVALID"

            print(_row(f"  {model} / {scenario}:"))
            print(_row(f"    {under_1s}/{total} turns under 1s ({pct_under:.0f}%)  →  {status}"))
            print(_row(f"    Median={med:.0f}ms  P95={p95:.0f}ms"))

    print(_row(""))
    print(_hline())
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Voice call turn-around latency benchmark",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=DEFAULT_MODELS,
        help=f"Models to benchmark (default: {' '.join(DEFAULT_MODELS)})",
    )
    parser.add_argument(
        "--rounds",
        type=int,
        default=DEFAULT_ROUNDS,
        help=f"Rounds per scenario (default: {DEFAULT_ROUNDS})",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        choices=["no-tools", "with-tools", "both"],
        default=["both"],
        help="Which scenarios to run (default: both)",
    )
    parser.add_argument(
        "--db-url",
        default=os.environ.get("DATABASE_URL", DEFAULT_DB_URL),
        help="Database URL",
    )
    parser.add_argument(
        "--vad-mode",
        nargs="+",
        default=["medium"],
        help="VAD modes to benchmark: low, medium, high (default: medium)",
    )
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    args = parser.parse_args()

    db_url = args.db_url
    if "psycopg2" in db_url:
        db_url = db_url.replace("psycopg2", "asyncpg")

    run_no_tools = "both" in args.scenarios or "no-tools" in args.scenarios
    run_with_tools = "both" in args.scenarios or "with-tools" in args.scenarios

    vad_modes = args.vad_mode
    valid_vad_modes = {"low", "medium", "high"}
    for vm in vad_modes:
        if vm not in valid_vad_modes:
            print(f"ERROR: Unknown vad-mode '{vm}'. Available: {sorted(valid_vad_modes)}")
            sys.exit(1)

    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    print("=" * 70)
    print("  Voice Call Latency Benchmark")
    print("=" * 70)
    print(f"  Started:   {ts}")
    print(f"  Models:    {', '.join(args.models)}")
    print(f"  VAD modes: {', '.join(vad_modes)}")
    print(f"  Rounds:    {args.rounds} per scenario")
    scenarios_label = ""
    if run_no_tools:
        scenarios_label += "No Tools "
    if run_with_tools:
        scenarios_label += "With Tools"
    print(f"  Scenarios: {scenarios_label.strip()}")
    print()

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password
    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)

    # Upload knowledge document for "with tools" scenario.
    doc_id = None
    if run_with_tools:
        if not DOC_PATH.exists():
            print(f"  Knowledge document not found: {DOC_PATH}")
            sys.exit(1)
        doc_id = upload_knowledge_document(API_BASE_URL, auth_headers, DOC_PATH)
        wait_for_processing(API_BASE_URL, auth_headers, doc_id)

    # Run benchmarks: {model: {scenario: [round_data, ...]}}
    all_results: dict[str, dict[str, list[dict]]] = {}

    for model in args.models:
        for vad_mode in vad_modes:
            # Key combines model + vad_mode when testing multiple VAD modes.
            result_key = f"{model} ({vad_mode})" if len(vad_modes) > 1 else model
            all_results[result_key] = {}

            if run_no_tools:
                no_tools_cfg = dict(NO_TOOLS_RESTAURANT)
                no_tools_cfg["vad_mode"] = vad_mode
                results = run_scenario(
                    API_BASE_URL,
                    auth_headers,
                    "No Tools",
                    no_tools_cfg,
                    NO_TOOLS_CALLER,
                    model,
                    args.rounds,
                    db_url,
                )
                all_results[result_key]["No Tools"] = results

                if run_with_tools:
                    print("\n  Waiting 10s between scenarios...")
                    time.sleep(10)

            if run_with_tools:
                with_tools_cfg = dict(WITH_TOOLS_RESTAURANT)
                with_tools_cfg["vad_mode"] = vad_mode
                results = run_scenario(
                    API_BASE_URL,
                    auth_headers,
                    "With Tools",
                    with_tools_cfg,
                    WITH_TOOLS_CALLER,
                    model,
                    args.rounds,
                    db_url,
                    doc_id=doc_id,
                )
                all_results[result_key]["With Tools"] = results

            is_last = model == args.models[-1] and vad_mode == vad_modes[-1]
            if not is_last:
                print("\n  Waiting 10s before next config...")
                time.sleep(10)

    # Report.
    print_latency_report(all_results)

    end_ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"  Completed: {end_ts}")

    # Exit code: 0 if we got data.
    has_data = any(rounds for scenarios in all_results.values() for rounds in scenarios.values())
    sys.exit(0 if has_data else 1)


if __name__ == "__main__":
    main()
