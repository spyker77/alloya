from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.config import CONFIG
from src.enums.telephony import CallStatusEnum
from src.schemas.analytics import GranularityEnum
from src.services.analytics import AnalyticsService


async def test_get_analytics_summary(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/summary", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["total_calls"] == 5
    assert data["completed_calls"] == 3
    assert data["error_calls"] == 2
    assert data["success_rate"] == 60.0
    assert data["total_duration"] == 450
    assert data["avg_duration"] == 150.0
    assert data["total_cost"] == 180
    assert data["avg_cost"] == 60
    assert data["sentiment"]["positive"] == 1
    assert data["sentiment"]["neutral"] == 1
    assert data["sentiment"]["negative"] == 1
    assert data["sentiment"]["total"] == 3


async def test_get_analytics_summary_empty(test_client, auth_headers):
    response = await test_client.get("/analytics/summary", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["total_calls"] == 0
    assert data["completed_calls"] == 0
    assert data["success_rate"] == 0.0
    assert data["sentiment"]["total"] == 0


async def test_get_analytics_summary_with_date_filter(test_client, auth_headers, calls_with_data):
    today = datetime.now(ZoneInfo(CONFIG.TIMEZONE)).date()
    start_date = (today - timedelta(days=7)).isoformat()
    end_date = today.isoformat()

    response = await test_client.get(
        f"/analytics/summary?start_date={start_date}&end_date={end_date}",
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total_calls"] == 5  # all calls are from today


async def test_get_analytics_summary_with_assistant_filter(test_client, auth_headers, calls_with_data, test_assistant):
    response = await test_client.get(
        f"/analytics/summary?assistant_id={test_assistant.id}",
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total_calls"] == 5


async def test_get_analytics_calls_hourly(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/calls?granularity=hour", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["granularity"] == "hour"
    assert "items" in data
    # Default HOUR range: end_date - 1 day to end_date = 2 days x 24h = 48 buckets.
    assert len(data["items"]) == 48

    # Sum across all hourly buckets must match fixture totals.
    assert sum(item["calls"] for item in data["items"]) == 5
    assert sum(item["completed"] for item in data["items"]) == 3
    assert sum(item["errors"] for item in data["items"]) == 2
    assert sum(item["duration"] for item in data["items"]) == 450


async def test_get_analytics_calls_daily(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/calls?granularity=day", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["granularity"] == "day"
    assert "items" in data
    assert len(data["items"]) == 7  # default 7 days
    assert "start_date" in data
    assert "end_date" in data

    # Check item structure.
    for item in data["items"]:
        assert "date" in item
        assert "calls" in item
        assert "completed" in item
        assert "errors" in item
        assert "duration" in item
        assert "cost" in item

    # Sum across daily buckets must match fixture totals.
    assert sum(item["calls"] for item in data["items"]) == 5
    assert sum(item["duration"] for item in data["items"]) == 450


async def test_get_analytics_calls_weekly(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/calls?granularity=week", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["granularity"] == "week"
    assert len(data["items"]) >= 1


async def test_get_analytics_calls_monthly(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/calls?granularity=month", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["granularity"] == "month"
    assert len(data["items"]) >= 1


async def test_get_analytics_calls_with_date_range(test_client, auth_headers, calls_with_data):
    today = datetime.now(ZoneInfo(CONFIG.TIMEZONE)).date()
    start_date = (today - timedelta(days=30)).isoformat()
    end_date = today.isoformat()

    response = await test_client.get(
        f"/analytics/calls?start_date={start_date}&end_date={end_date}&granularity=day",
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["start_date"] == start_date
    assert data["end_date"] == end_date


async def test_get_analytics_assistants(test_client, auth_headers, calls_with_data, test_assistant):
    response = await test_client.get("/analytics/assistants", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert "items" in data
    assert len(data["items"]) == 1  # one assistant with calls

    assistant_stats = data["items"][0]
    assert assistant_stats["assistant_id"] == str(test_assistant.id)
    assert assistant_stats["name"] == test_assistant.name
    assert assistant_stats["total_calls"] == 5
    assert assistant_stats["completed_calls"] == 3
    assert assistant_stats["error_calls"] == 2
    assert assistant_stats["success_rate"] == 60.0
    assert assistant_stats["total_duration"] == 450
    assert assistant_stats["avg_duration"] == 150.0
    assert assistant_stats["total_cost"] == 180
    assert assistant_stats["avg_cost"] == 60
    assert assistant_stats["avg_sentiment_score"] is not None


async def test_get_analytics_assistants_empty(test_client, auth_headers):
    response = await test_client.get("/analytics/assistants", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["items"] == []


async def test_analytics_unauthorized(test_client):
    response = await test_client.get("/analytics/summary")
    assert response.status_code == 401

    response = await test_client.get("/analytics/calls")
    assert response.status_code == 401

    response = await test_client.get("/analytics/assistants")
    assert response.status_code == 401


async def test_calls_analytics_buckets_on_local_day_not_utc(db_session, test_user, create_call):
    tz = ZoneInfo(CONFIG.TIMEZONE)
    late_utc = datetime(2026, 6, 15, 23, 30, tzinfo=UTC)
    early_utc = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
    late_local_day = late_utc.astimezone(tz).date()
    early_local_day = early_utc.astimezone(tz).date()
    if late_local_day == early_local_day:
        pytest.skip("configured timezone keeps both calls on the same local day — nothing to distinguish")

    await create_call(status=CallStatusEnum.COMPLETED, created_at=late_utc)
    await create_call(status=CallStatusEnum.COMPLETED, created_at=early_utc)
    await db_session.commit()

    result = await AnalyticsService(db_session).get_calls_analytics(
        test_user.workspace_id,
        start_date=min(early_local_day, late_local_day),
        end_date=max(early_local_day, late_local_day),
        granularity=GranularityEnum.DAY,
    )
    by_day = {item.date: item.calls for item in result.items}
    assert by_day[early_local_day.isoformat()] == 1
    assert by_day[late_local_day.isoformat()] == 1
    # The late call must NOT sit in its UTC day when that differs from its local day.
    assert late_utc.date().isoformat() != late_local_day.isoformat()


def at_local(day: date, hour: int, minute: int, second: int, microsecond: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, microsecond, tzinfo=ZoneInfo(CONFIG.TIMEZONE))


async def test_summary_cost_respects_local_day_boundaries(db_session, test_user, create_call):
    start_day = date(2026, 3, 10)
    end_day = date(2026, 3, 12)

    await create_call(created_at=at_local(start_day, 0, 0, 0), billed_cost=100)
    await create_call(created_at=at_local(end_day, 23, 59, 59, 999999), billed_cost=200)
    await create_call(created_at=at_local(start_day - timedelta(days=1), 23, 59, 59, 999999), billed_cost=400)
    await create_call(created_at=at_local(end_day + timedelta(days=1), 0, 0, 0), billed_cost=800)
    await db_session.commit()

    summary = await AnalyticsService(db_session).get_summary(
        test_user.workspace_id,
        start_date=start_day,
        end_date=end_day,
    )

    assert summary.total_calls == 2
    assert summary.total_cost == 300
    assert summary.avg_cost == 150


async def test_assistants_analytics_keeps_edge_call_and_drops_the_next_day(
    db_session,
    test_user,
    test_assistant,
    create_call,
):
    end_day = date(2026, 3, 12)
    await create_call(created_at=at_local(end_day, 23, 59, 59, 999999), billed_cost=500, assistant_id=test_assistant.id)
    await db_session.commit()

    service = AnalyticsService(db_session)

    inside = await service.get_assistants_analytics(
        test_user.workspace_id,
        start_date=end_day - timedelta(days=2),
        end_date=end_day,
    )
    assert len(inside.items) == 1
    assert inside.items[0].total_cost == 500

    outside = await service.get_assistants_analytics(
        test_user.workspace_id,
        start_date=end_day + timedelta(days=1),
        end_date=end_day + timedelta(days=2),
    )
    assert len(outside.items) == 0


async def test_calls_analytics_range_excludes_the_day_before_start(db_session, test_user, create_call):
    window_day = date(2026, 6, 15)
    if at_local(window_day, 0, 0, 0).utcoffset() <= timedelta(minutes=30):
        pytest.skip("configured timezone offset is too small to separate a local day from its UTC day")

    await create_call(created_at=at_local(window_day, 0, 0, 0), billed_cost=100)
    await create_call(created_at=at_local(window_day - timedelta(days=1), 23, 59, 59, 999999), billed_cost=100)
    await db_session.commit()

    result = await AnalyticsService(db_session).get_calls_analytics(
        test_user.workspace_id,
        start_date=window_day,
        end_date=window_day,
        granularity=GranularityEnum.DAY,
    )

    assert sum(item.calls for item in result.items) == 1


async def test_assistants_analytics_ignores_a_call_owned_by_another_workspace(
    db_session,
    test_user,
    test_assistant,
    create_call,
    create_test_user,
):
    other = await create_test_user()
    day = date(2026, 3, 12)

    await create_call(created_at=at_local(day, 12, 0, 0), billed_cost=100, assistant_id=test_assistant.id)
    stray = await create_call(created_at=at_local(day, 12, 0, 0), billed_cost=999, assistant_id=test_assistant.id)
    stray.workspace_id = other.workspace_id
    await db_session.commit()

    result = await AnalyticsService(db_session).get_assistants_analytics(
        test_user.workspace_id,
        start_date=day,
        end_date=day,
    )

    assert len(result.items) == 1
    assert result.items[0].total_calls == 1
    assert result.items[0].total_cost == 100


async def test_calls_analytics_rejects_the_bucket_bomb(test_client, auth_headers):
    response = await test_client.get(
        "/analytics/calls?granularity=hour&start_date=0001-01-02&end_date=9999-12-31",
        headers=auth_headers,
    )

    assert response.status_code == 422, "an unbounded hourly span generates ~87M buckets on the event loop"
    assert "максимум" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    ("granularity", "span_days"),
    [("hour", 31), ("day", 366), ("week", 1100), ("month", 3660)],
)
async def test_calls_analytics_span_cap_is_per_granularity(test_client, auth_headers, granularity, span_days):
    end = date(2026, 1, 1)
    ok = await test_client.get(
        f"/analytics/calls?granularity={granularity}"
        f"&start_date={(end - timedelta(days=span_days)).isoformat()}&end_date={end.isoformat()}",
        headers=auth_headers,
    )
    over = await test_client.get(
        f"/analytics/calls?granularity={granularity}"
        f"&start_date={(end - timedelta(days=span_days + 1)).isoformat()}&end_date={end.isoformat()}",
        headers=auth_headers,
    )

    assert ok.status_code == 200
    assert over.status_code == 422


async def test_analytics_rejects_reversed_range(test_client, auth_headers):
    response = await test_client.get(
        "/analytics/calls?start_date=2026-06-01&end_date=2026-01-01",
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert "позже" in response.json()["error"]["message"]


async def test_summary_still_allows_all_time_without_dates(test_client, auth_headers, calls_with_data):
    response = await test_client.get("/analytics/summary", headers=auth_headers)

    assert response.status_code == 200, "no dates means all time — the cap must not break that"
