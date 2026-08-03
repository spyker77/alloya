from datetime import date
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from src.enums.common import CurrencyEnum


class GranularityEnum(StrEnum):
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


MAX_SPAN_DAYS: dict[GranularityEnum, int] = {
    GranularityEnum.HOUR: 31,
    GranularityEnum.DAY: 366,
    GranularityEnum.WEEK: 1100,
    GranularityEnum.MONTH: 3660,
}


class SentimentBreakdown(BaseModel):
    positive: int
    neutral: int
    negative: int
    total: int


class AnalyticsSummary(BaseModel):
    total_calls: int
    completed_calls: int
    error_calls: int
    success_rate: float
    total_duration: int
    avg_duration: float
    # Minor currency units — kopecks for RUB, kapejka for BYN, tiyn for KZT, cents for EUR/USD.
    total_cost: int
    avg_cost: int
    currency: CurrencyEnum
    sentiment: SentimentBreakdown


class AnalyticsCallsItem(BaseModel):
    date: str
    calls: int
    completed: int
    errors: int
    duration: int
    cost: int
    currency: CurrencyEnum


class AnalyticsCallsResponse(BaseModel):
    items: list[AnalyticsCallsItem]
    granularity: GranularityEnum
    start_date: date
    end_date: date


class AnalyticsAssistantItem(BaseModel):
    assistant_id: UUID
    name: str
    total_calls: int
    completed_calls: int
    error_calls: int
    success_rate: float
    total_duration: int
    avg_duration: float
    total_cost: int
    avg_cost: int
    currency: CurrencyEnum
    avg_sentiment_score: float | None = Field(..., description="Null when no calls with sentiment in window")


class AnalyticsAssistantsResponse(BaseModel):
    items: list[AnalyticsAssistantItem]
    start_date: date
    end_date: date
