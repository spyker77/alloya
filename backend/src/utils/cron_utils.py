from datetime import datetime
from typing import Annotated

from croniter import croniter
from pydantic import AfterValidator


def is_valid_cron(cron_expression: str | None) -> bool:
    if not cron_expression:
        return False
    if len(cron_expression.strip().split()) != 5:
        return False
    return croniter.is_valid(cron_expression)


def validate_cron(v: str | None) -> str | None:
    if v is None:
        return None
    if len(v.strip().split()) != 5:
        raise ValueError(f"Invalid cron expression (expected 5 fields): {v}")
    if not croniter.is_valid(v):
        raise ValueError(f"Invalid cron expression: {v}")
    return v


CronExpression = Annotated[str | None, AfterValidator(validate_cron)]


def cron_matches_now(cron_expression: str | None, now: datetime) -> bool:
    if not cron_expression:
        return False
    if not croniter.is_valid(cron_expression):
        return False
    return croniter.match(cron_expression, now)
