from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.schemas.campaign import CampaignCreate
from src.schemas.website_knowledge import WebsiteSourceCreate
from src.utils.cron_utils import cron_matches_now, is_valid_cron, validate_cron


@pytest.mark.parametrize(
    "expr",
    [
        "* * * * *",
        "30 14 * * *",
        "*/5 * * * *",
        "0 9-17 * * 1-5",
        "0 0 1 * *",
        "30 14 * * 1,3,5",
        "0 */2 * * *",
        "0 9 * * 0",
        "0 9 * * 7",  # 7 as Sunday
    ],
)
def test_is_valid_cron_accepts_valid(expr: str):
    assert is_valid_cron(expr) is True


@pytest.mark.parametrize(
    "expr",
    [
        "invalid cron",
        "",
        None,
        "* * *",  # too few fields
        "* * * * * *",  # too many fields (6-field with seconds not allowed)
        "60 * * * *",  # minute > 59
        "* 25 * * *",  # hour > 23
        "* * 32 * *",  # day > 31
        "* * * 13 *",  # month > 12
        "* * * * 8",  # weekday > 7
        "abc * * * *",
    ],
)
def test_is_valid_cron_rejects_invalid(expr: str | None):
    assert is_valid_cron(expr) is False


def test_cron_matches_now_every_minute():
    now = datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC)
    assert cron_matches_now("* * * * *", now) is True


@pytest.mark.parametrize(
    "hour,minute,expected",
    [
        (14, 30, True),
        (14, 31, False),
    ],
)
def test_cron_matches_now_specific_minute(hour: int, minute: int, expected: bool):
    now = datetime(2025, 1, 26, hour, minute, 0, tzinfo=UTC)
    assert cron_matches_now("30 14 * * *", now) is expected


@pytest.mark.parametrize(
    "minute,expected",
    [
        (0, True),
        (5, True),
        (10, True),
        (3, False),
    ],
)
def test_cron_matches_now_every_5_minutes(minute: int, expected: bool):
    now = datetime(2025, 1, 26, 14, minute, 0, tzinfo=UTC)
    assert cron_matches_now("*/5 * * * *", now) is expected


@pytest.mark.parametrize(
    "cron_expression",
    [
        "invalid cron",
        "",
        None,
    ],
)
def test_cron_matches_now_invalid_expression(cron_expression: str | None):
    now = datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC)
    assert cron_matches_now(cron_expression, now) is False


@pytest.mark.parametrize(
    "cron_expression,date,expected",
    [
        ("30 14 * * 0", datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC), True),  # Sunday matches
        ("30 14 * * 1", datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC), False),  # Monday doesn't match Sunday
    ],
)
def test_cron_matches_now_weekday(cron_expression: str, date: datetime, expected: bool):
    assert cron_matches_now(cron_expression, date) is expected


@pytest.mark.parametrize(
    "date,expected",
    [
        (datetime(2025, 1, 27, 14, 30, 0, tzinfo=UTC), True),  # Monday matches
        (datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC), False),  # Sunday doesn't match
    ],
)
def test_cron_matches_now_range(date: datetime, expected: bool):
    assert cron_matches_now("30 14 * * 1-5", date) is expected


@pytest.mark.parametrize(
    "date,expected",
    [
        (datetime(2025, 1, 27, 14, 30, 0, tzinfo=UTC), True),  # Monday matches
        (datetime(2025, 1, 28, 14, 30, 0, tzinfo=UTC), False),  # Tuesday doesn't match
    ],
)
def test_cron_matches_now_list(date: datetime, expected: bool):
    assert cron_matches_now("30 14 * * 1,3,5", date) is expected


@pytest.mark.parametrize(
    "hour,expected",
    [
        (9, True),
        (17, True),
        (18, False),
    ],
)
def test_cron_matches_now_hour_range(hour: int, expected: bool):
    now = datetime(2025, 1, 26, hour, 0, 0, tzinfo=UTC)
    assert cron_matches_now("0 9-17 * * *", now) is expected


@pytest.mark.parametrize(
    "day,expected",
    [
        (15, True),
        (16, False),
    ],
)
def test_cron_matches_now_day_of_month(day: int, expected: bool):
    now = datetime(2025, 1, day, 14, 30, 0, tzinfo=UTC)
    assert cron_matches_now("30 14 15 * *", now) is expected


@pytest.mark.parametrize(
    "month,expected",
    [
        (1, True),
        (2, False),
    ],
)
def test_cron_matches_now_month(month: int, expected: bool):
    now = datetime(2025, month, 26, 14, 30, 0, tzinfo=UTC)
    assert cron_matches_now("30 14 * 1 *", now) is expected


@pytest.mark.parametrize(
    "date,expected",
    [
        (datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC), True),  # Sunday matches (7 treated as 0)
        (datetime(2025, 1, 27, 14, 30, 0, tzinfo=UTC), False),  # Monday doesn't match
    ],
)
def test_cron_matches_now_weekday_7_as_sunday(date: datetime, expected: bool):
    assert cron_matches_now("30 14 * * 7", date) is expected


@pytest.mark.parametrize(
    "cron_expression,date,expected",
    [
        ("*/10 * * * *", datetime(2025, 1, 26, 14, 20, 0, tzinfo=UTC), True),
        ("*/10 * * * *", datetime(2025, 1, 26, 14, 7, 0, tzinfo=UTC), False),
        ("30 14 * * 6,7", datetime(2025, 1, 26, 14, 30, 0, tzinfo=UTC), True),  # Sunday (7 normalized)
    ],
)
def test_cron_matches_now_edge_cases(cron_expression: str, date: datetime, expected: bool):
    assert cron_matches_now(cron_expression, date) is expected


def test_website_source_create_rejects_invalid_cron():
    with pytest.raises(ValidationError, match="Invalid cron expression"):
        WebsiteSourceCreate(url="https://example.com", cron_expression="not valid")


def test_website_source_create_accepts_valid_cron():
    s = WebsiteSourceCreate(url="https://example.com", cron_expression="0 9 * * 1-5")
    assert s.cron_expression == "0 9 * * 1-5"


def test_website_source_create_accepts_none_cron():
    s = WebsiteSourceCreate(url="https://example.com", cron_expression=None)
    assert s.cron_expression is None


def test_website_source_create_normalizes_empty_to_none():
    s = WebsiteSourceCreate(url="https://example.com", cron_expression="")
    assert s.cron_expression is None


def test_campaign_create_rejects_invalid_cron():
    with pytest.raises(ValidationError, match="Invalid cron expression"):
        CampaignCreate(name="Test", assistant_id=uuid4(), cron_expression="bad")


def test_campaign_create_accepts_valid_cron():
    c = CampaignCreate(name="Test", assistant_id=uuid4(), cron_expression="*/30 * * * *")
    assert c.cron_expression == "*/30 * * * *"


def test_validate_cron_rejects_syntactically_valid_looking_but_invalid():
    # 5 fields but semantically invalid (minute > 59).
    with pytest.raises(ValueError, match="Invalid cron expression"):
        validate_cron("60 * * * *")
