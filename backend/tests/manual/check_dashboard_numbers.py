import argparse
import asyncio
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx2
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.manual._helper import DEFAULT_DB_URL, check_server, get_auth_headers

from src.config import CONFIG

API_BASE_URL = "http://localhost:8000"

SUMMARY_SQL = text(
    """
    SELECT count(*) AS total_calls,
           count(*) FILTER (WHERE status = 'COMPLETED') AS completed_calls,
           count(*) FILTER (WHERE status = 'ERROR') AS error_calls,
           coalesce(sum(duration), 0) AS total_duration,
           coalesce(sum(billed_cost), 0) AS total_cost,
           count(*) FILTER (WHERE sentiment = 'POSITIVE') AS positive,
           count(*) FILTER (WHERE sentiment = 'NEUTRAL') AS neutral,
           count(*) FILTER (WHERE sentiment = 'NEGATIVE') AS negative,
           count(*) FILTER (WHERE sentiment IS NOT NULL) AS sentiment_total
    FROM calls
    WHERE workspace_id = :workspace_id AND created_at >= :start AND created_at < :end
    """
)

PER_ASSISTANT_SQL = text(
    """
    SELECT assistant_id::text AS assistant_id,
           count(*) AS total_calls,
           count(*) FILTER (WHERE status = 'COMPLETED') AS completed_calls,
           coalesce(sum(duration), 0) AS total_duration
    FROM calls
    WHERE workspace_id = :workspace_id AND created_at >= :start AND created_at < :end AND assistant_id IS NOT NULL
    GROUP BY assistant_id
    """
)


def _window(days: int) -> tuple[date, date, datetime, datetime]:
    tz = ZoneInfo(CONFIG.TIMEZONE)
    today = datetime.now(tz).date()
    start_day = today - timedelta(days=days - 1)
    start = datetime.combine(start_day, datetime.min.time(), tz)
    end = datetime.combine(today + timedelta(days=1), datetime.min.time(), tz)
    return start_day, today, start, end


def _expected_summary(row) -> dict:
    total = int(row.total_calls)
    completed = int(row.completed_calls)
    total_duration = int(row.total_duration)
    total_cost = int(row.total_cost)
    return {
        "total_calls": total,
        "completed_calls": completed,
        "error_calls": int(row.error_calls),
        "success_rate": round(completed / total * 100, 1) if total else 0.0,
        "total_duration": total_duration,
        "avg_duration": round(total_duration / completed, 1) if completed else 0.0,
        "total_cost": total_cost,
        "avg_cost": total_cost // completed if completed else 0,
        "sentiment": {
            "positive": int(row.positive),
            "neutral": int(row.neutral),
            "negative": int(row.negative),
            "total": int(row.sentiment_total),
        },
    }


def _diff(expected: dict, actual: dict, prefix: str = "") -> list[str]:
    problems = []
    for key, want in expected.items():
        got = actual.get(key)
        if isinstance(want, dict):
            problems += _diff(want, got or {}, f"{prefix}{key}.")
        elif got != want:
            problems.append(f"{prefix}{key}: api={got!r} db={want!r}")
    return problems


async def _run(args: argparse.Namespace) -> int:
    check_server(args.base_url)
    headers = get_auth_headers(args.base_url)
    with httpx2.Client(base_url=args.base_url, headers=headers, timeout=30) as client:
        workspace_id = client.get("/api/workspace").raise_for_status().json()["id"]
        start_day, end_day, start, end = _window(args.days)
        params = {"start_date": start_day.isoformat(), "end_date": end_day.isoformat()}
        summary = client.get("/api/analytics/summary", params=params).raise_for_status().json()
        assistants = client.get("/api/analytics/assistants", params=params).raise_for_status().json()
        calls_series = (
            client.get("/api/analytics/calls", params={**params, "granularity": "day"}).raise_for_status().json()
        )

    engine = create_async_engine(args.db_url)
    try:
        async with engine.connect() as conn:
            bind = {"workspace_id": workspace_id, "start": start, "end": end}
            row = (await conn.execute(SUMMARY_SQL, bind)).one()
            per_assistant = {r.assistant_id: r for r in (await conn.execute(PER_ASSISTANT_SQL, bind)).all()}
    finally:
        await engine.dispose()

    problems = _diff(_expected_summary(row), summary)
    api_assistants = {item["assistant_id"]: item for item in assistants["items"]}
    for assistant_id, expected_row in per_assistant.items():
        got = api_assistants.get(assistant_id)
        if got is None:
            problems.append(
                f"assistant {assistant_id}: absent from /analytics/assistants, db total_calls={expected_row.total_calls}"
            )
            continue
        for key in ("total_calls", "completed_calls", "total_duration"):
            if int(got.get(key, -1)) != int(getattr(expected_row, key)):
                problems.append(f"assistant {assistant_id} {key}: api={got.get(key)} db={getattr(expected_row, key)}")
    series_total = sum(int(item["calls"]) for item in calls_series["items"])
    if series_total != int(row.total_calls):
        problems.append(f"calls series sums to {series_total}, summary total_calls={row.total_calls}")

    print(f"workspace {workspace_id}, window {start_day}..{end_day} ({CONFIG.TIMEZONE})")
    print(
        f"db: total={row.total_calls} completed={row.completed_calls} errors={row.error_calls} duration={row.total_duration}s cost={row.total_cost}"
    )
    print(f"api summary: {summary}")
    if problems:
        print("MISMATCHES:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("OK: every summary field, every per-assistant row and the daily series agree with the database")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recompute the dashboard analytics from raw SQL and compare with the API."
    )
    parser.add_argument("--base-url", default=API_BASE_URL)
    parser.add_argument("--db-url", default=DEFAULT_DB_URL)
    parser.add_argument("--days", type=int, default=30)
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_parse_args())))
