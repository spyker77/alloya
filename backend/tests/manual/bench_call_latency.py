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

from src.ai.models import DEFAULT_REALTIME_MODEL

from ._helper import (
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
DEFAULT_MODELS = [DEFAULT_REALTIME_MODEL]  # the production Yandex realtime model
DEFAULT_ROUNDS = 10

# Competitor benchmark thresholds (milliseconds).
# >1200ms = poor, clearly noticeable lag


# Knowledge document used for "with tools" scenario.
DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"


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
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}

# Scenario B: With tools — triggers native file_search, measures tool overhead.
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
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}


def find_inbound_call(base_url: str, auth_headers: dict, outbound_call_id: str) -> dict | None:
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
    cost_details = fetch_cost_details_from_db(call_id, db_url, max_retries=15)
    if not cost_details:
        return None
    return cost_details.get("turn_latency")


def pctl(values: list[float], p: float) -> float:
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
    inference = latency.get("inference", {})
    tool_timings = latency.get("tool_timings", {})

    i_vals = inference.get("values_ms", [])

    print(f"\n  ⏱️  Inference ({n} turns):")
    print(f"  {'Turn':<6} {'Inference':>10}")
    print(f"  {'─' * 20}")
    for t in range(n):
        i = i_vals[t] if t < len(i_vals) else 0
        cold = " ←cold" if t == 0 else ""
        print(f"  {t:<6} {i:>9.1f}ms{cold}")
    print(f"  {'─' * 20}")
    print(f"  Median {inference.get('median', 0):>9.1f}ms")

    # Print tool timing breakdown if available.
    if tool_timings:
        print("\n  🔧 Tool Timings:")
        for turn_idx_str, timing in sorted(tool_timings.items(), key=lambda x: int(x[0])):
            turn_idx = int(turn_idx_str)
            total = timing.get("total_ms", 0)
            search_total = timing.get("search_total_ms")
            parts = [f"total={total:.0f}ms"]
            if search_total is not None:
                overhead = total - search_total if search_total else 0
                parts.append(f"overhead={overhead:.0f}ms")
            print(f"    Turn {turn_idx}: {', '.join(parts)}")

    return {
        "call_id": target_call_id,
        "turn_count": n,
        "inference_values": i_vals,
        "inference_stats": inference,
        "tool_timings": tool_timings,
        "timestamp": ts,
    }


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


W = 96


def _hline(char="="):
    return f"+{char * W}+"


def _row(text):
    return f"|  {text:<{W - 2}}|"


def print_methodology():
    print(f"\n{_hline()}")
    print(f"|{'METHODOLOGY':^{W}}|")
    print(_hline("-"))
    print(_row(""))
    print(_row("What is measured (server-side, monotonic clock):"))
    print(_row("  • inference_ms: speech_stopped → first response audio delta (LLM + TTS)"))
    print(_row("    The ONLY measured turn latency — it is what prod displays as «Задержка»."))
    print(_row(""))
    print(_row("What this rig CANNOT measure:"))
    print(_row("  • Felt latency (caller's last word → first audio). The server never learns when the caller"))
    print(_row("    stopped talking, only when Yandex says so. Add the VAD window and you get an estimate, not"))
    print(_row("    a measurement — the endpoint fires 542–1019ms on a 700ms window (measured 2026-07-16)."))
    print(_row("    Measure it where the caller audio is ours: probe_yandex_endpointing --sweep (~840ms @ 700)."))
    print(_row("  • Network overhead (Exolve carrier + LiveKit media edge + buffer + jitter)."))
    print(_row(""))
    print(_row("Environment:"))
    print(_row("  • AI-to-AI loopback calls via LiveKit + Exolve (not human callers)"))
    print(_row("  • Backend and the LiveKit media edge in the same region"))
    print(_row(""))
    print(_row("Caveats:"))
    print(_row("  • Turn 0 (cold start) typically has higher latency — reported separately"))
    print(_row("  • Network jitter, Exolve/LiveKit load, and Yandex capacity affect results"))
    print(_row("  • AI callers may not perfectly replicate human speech patterns"))
    print(_row("  • Tool timings include DB connection pool overhead"))
    print(_row(""))
    print(_hline("-"))


def print_latency_report(
    all_results: dict[str, dict[str, list[dict]]],
) -> None:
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
            all_inference: list[float] = []
            cold_inference: list[float] = []  # turn 0 only
            warm_inference: list[float] = []  # turn 1+
            all_tool_timings: list[dict] = []

            for r in rounds:
                i_vals = r["inference_values"]
                all_inference.extend(i_vals)
                if i_vals:
                    cold_inference.append(i_vals[0])
                    warm_inference.extend(i_vals[1:])
                all_tool_timings.extend(r.get("tool_timings", {}).values())

            total_turns = len(all_inference)
            n_rounds = len(rounds)

            print(_row(f"  {scenario} ({n_rounds} rounds, {total_turns} turns total)"))
            print(_row(""))

            print(_row(f"  {'':20} {'Inference':>10}"))
            print(_row(f"  {'':20} {'─' * 10}"))

            def _stat_row(label, i_vals, fn):
                i = fn(i_vals) if i_vals else 0
                print(_row(f"  {label:<20} {i:>9.0f}ms"))

            _stat_row("Min", all_inference, min)
            _stat_row("P25", all_inference, lambda v: pctl(v, 25))
            _stat_row("Median (P50)", all_inference, lambda v: pctl(v, 50))
            _stat_row("Mean", all_inference, lambda v: statistics.mean(v))
            _stat_row("P75", all_inference, lambda v: pctl(v, 75))
            _stat_row("P90", all_inference, lambda v: pctl(v, 90))
            _stat_row("P95", all_inference, lambda v: pctl(v, 95))
            _stat_row("P99", all_inference, lambda v: pctl(v, 99))
            _stat_row("Max", all_inference, max)

            if len(all_inference) >= 2:
                std = statistics.stdev(all_inference)
                print(_row(f"  {'Std Dev':<20} {std:>9.0f}ms"))

            # 95% CI on mean.
            if len(all_inference) >= 2:
                ci_lo, ci_hi = ci95(all_inference)
                print(_row(f"  {'95% CI (mean)':<20} [{ci_lo:>.0f}ms, {ci_hi:>.0f}ms]"))

            print(_row(""))

            # Cold-start vs warm split.
            print(_row("  COLD START (Turn 0) vs WARM (Turn 1+):"))
            if cold_inference:
                cold_med = pctl(cold_inference, 50)
                print(_row(f"    Cold start (n={len(cold_inference)}):  median={cold_med:.0f}ms"))
            if warm_inference:
                warm_med = pctl(warm_inference, 50)
                warm_p95 = pctl(warm_inference, 95)
                print(_row(f"    Warm turns (n={len(warm_inference)}):  median={warm_med:.0f}ms  P95={warm_p95:.0f}ms"))
            print(_row(""))

            # Felt latency (caller's last word → first audio) is NOT derivable here: the server never learns
            # when the caller stopped talking, only when Yandex says so. Measure it where the caller audio is ours:
            #   python -m tests.manual.probe_yandex_endpointing --sweep 900 700 500
            print(_row("  FELT LATENCY: not measurable from this rig — see probe_yandex_endpointing --sweep"))
            print(_row(""))

            # Tool timing breakdown.
            if all_tool_timings:
                print(_row("  TOOL TIMING BREAKDOWN:"))
                totals = [t.get("total_ms", 0) for t in all_tool_timings if t.get("total_ms")]
                overheads = [
                    t["total_ms"] - t["search_total_ms"]
                    for t in all_tool_timings
                    if t.get("total_ms") and t.get("search_total_ms") is not None
                ]

                if totals:
                    print(_row(f"    Total (n={len(totals)}):     median={pctl(totals, 50):.0f}ms"))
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

        nt_inference: list[float] = []
        wt_inference: list[float] = []
        for r in no_tools:
            nt_inference.extend(r["inference_values"])
        for r in with_tools:
            wt_inference.extend(r["inference_values"])

        nt_med, wt_med = pctl(nt_inference, 50), pctl(wt_inference, 50)
        nt_p95, wt_p95 = pctl(nt_inference, 95), pctl(wt_inference, 95)

        print(_row(f"  {model}:"))
        print(
            _row(
                f"    Inference median: No Tools={nt_med:.0f}ms  With Tools={wt_med:.0f}ms  Δ={wt_med - nt_med:+.0f}ms"
            )
        )
        print(
            _row(
                f"    Inference P95:    No Tools={nt_p95:.0f}ms  With Tools={wt_p95:.0f}ms  Δ={wt_p95 - nt_p95:+.0f}ms"
            )
        )
        print(_row(""))

    # COMPETITIVE BENCHMARK and SUB-1-SECOND CLAIM VALIDATION lived here and were DELETED 2026-07-16, not
    # rewritten. Both graded `pipeline_ms`, which was never measured: state.py computed it as the CONFIGURED vad
    # window + inference, so its "Frame Gap" column was a constant with stdev 0 and an A grade (<500ms) was
    # arithmetically impossible against a 700ms floor. Competitor figures (Synthflow ~600ms, Bland ~500ms, Vapi
    # ~800ms) are END-TO-END felt latency — and felt latency is NOT derivable from this rig, because the server
    # never learns when the caller stopped talking, only when Yandex says so. Measure it where the caller audio is
    # ours, then compare:  python -m tests.manual.probe_yandex_endpointing --sweep 900 700 500
    # (measured 2026-07-16: ~840ms felt at the shipped 700ms window).
    print(_row(""))
    print(_hline())
    print()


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
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    args = parser.parse_args()

    db_url = args.db_url
    if "psycopg2" in db_url:
        db_url = db_url.replace("psycopg2", "asyncpg")

    run_no_tools = "both" in args.scenarios or "no-tools" in args.scenarios
    run_with_tools = "both" in args.scenarios or "with-tools" in args.scenarios

    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    print("=" * 70)
    print("  Voice Call Latency Benchmark")
    print("=" * 70)
    print(f"  Started:   {ts}")
    print(f"  Models:    {', '.join(args.models)}")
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
        result_key = model
        all_results[result_key] = {}

        if run_no_tools:
            no_tools_cfg = dict(NO_TOOLS_RESTAURANT)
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

        is_last = model == args.models[-1]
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
