import logging
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.common import CurrencyEnum
from src.enums.telephony import CallStatusEnum, SentimentEnum
from src.infrastructure.db import get_db
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.workspace import Workspace
from src.schemas.analytics import (
    AnalyticsAssistantItem,
    AnalyticsAssistantsResponse,
    AnalyticsCallsItem,
    AnalyticsCallsResponse,
    AnalyticsSummary,
    GranularityEnum,
    SentimentBreakdown,
)
from src.utils.db_utils import local_ts
from src.utils.time_utils import current_business_time, local_day_end, local_day_start

logger = logging.getLogger(__name__)


class AnalyticsService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _to_float(value) -> float:
        if value is None:
            return 0.0
        return float(value)

    @staticmethod
    def _to_int(value) -> int:
        # Coerce Decimal/bigint sum → int (schema requires int).
        if value is None:
            return 0
        return int(value)

    async def _get_workspace_currency(self, workspace_id: UUID) -> CurrencyEnum:
        return (await self.db.get_one(Workspace, workspace_id)).billing_currency

    async def get_summary(
        self,
        workspace_id: UUID,
        start_date: date | None = None,
        end_date: date | None = None,
        assistant_id: UUID | None = None,
    ) -> AnalyticsSummary:
        query = select(
            func.count(Call.id).label("total_calls"),
            func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed_calls"),
            func.sum(case((Call.status == CallStatusEnum.ERROR, 1), else_=0)).label("error_calls"),
            func.coalesce(func.sum(Call.duration), 0).label("total_duration"),
            func.coalesce(func.sum(Call.billed_cost), 0).label("total_cost"),
            func.sum(case((Call.sentiment == SentimentEnum.POSITIVE, 1), else_=0)).label("positive"),
            func.sum(case((Call.sentiment == SentimentEnum.NEUTRAL, 1), else_=0)).label("neutral"),
            func.sum(case((Call.sentiment == SentimentEnum.NEGATIVE, 1), else_=0)).label("negative"),
            func.sum(case((Call.sentiment.isnot(None), 1), else_=0)).label("sentiment_total"),
        ).where(Call.workspace_id == workspace_id)

        if start_date:
            query = query.where(Call.created_at >= local_day_start(start_date, CONFIG.TIMEZONE))
        if end_date:
            query = query.where(Call.created_at < local_day_end(end_date, CONFIG.TIMEZONE))
        if assistant_id:
            query = query.where(Call.assistant_id == assistant_id)

        result = await self.db.execute(query)
        row = result.one()

        total_calls = row.total_calls or 0
        completed_calls = int(row.completed_calls or 0)
        total_duration = int(row.total_duration or 0)
        total_cost = self._to_int(row.total_cost)
        currency = await self._get_workspace_currency(workspace_id)

        return AnalyticsSummary(
            total_calls=total_calls,
            completed_calls=completed_calls,
            error_calls=int(row.error_calls or 0),
            success_rate=round((completed_calls / total_calls * 100), 1) if total_calls > 0 else 0.0,
            total_duration=total_duration,
            avg_duration=round(total_duration / completed_calls, 1) if completed_calls > 0 else 0.0,
            total_cost=total_cost,
            avg_cost=(total_cost // completed_calls) if completed_calls > 0 else 0,
            currency=currency,
            sentiment=SentimentBreakdown(
                positive=int(row.positive or 0),
                neutral=int(row.neutral or 0),
                negative=int(row.negative or 0),
                total=int(row.sentiment_total or 0),
            ),
        )

    async def get_calls_analytics(
        self,
        workspace_id: UUID,
        start_date: date,
        end_date: date,
        granularity: GranularityEnum = GranularityEnum.DAY,
        assistant_id: UUID | None = None,
    ) -> AnalyticsCallsResponse:
        buckets = self._generate_date_buckets(start_date, end_date, granularity)

        date_format = self._get_date_format(granularity)
        period_expr = func.to_char(local_ts(Call.created_at, CONFIG.TIMEZONE), date_format).label("period")

        query = (
            select(
                period_expr,
                func.count(Call.id).label("calls"),
                func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed"),
                func.sum(case((Call.status == CallStatusEnum.ERROR, 1), else_=0)).label("errors"),
                func.coalesce(func.sum(Call.duration), 0).label("duration"),
                func.coalesce(func.sum(Call.billed_cost), 0).label("cost"),
            )
            .where(Call.workspace_id == workspace_id)
            .where(Call.created_at >= local_day_start(start_date, CONFIG.TIMEZONE))
            .where(Call.created_at < local_day_end(end_date, CONFIG.TIMEZONE))
            .group_by(period_expr)
            .order_by(period_expr)
        )

        if assistant_id:
            query = query.where(Call.assistant_id == assistant_id)

        result = await self.db.execute(query)
        rows = result.all()

        data_lookup = {row.period: row for row in rows}
        currency = await self._get_workspace_currency(workspace_id)

        # Fill empty buckets too.
        items = []
        for bucket_date in buckets:
            period_key = self._format_date_for_period(bucket_date, granularity)
            row = data_lookup.get(period_key)

            items.append(
                AnalyticsCallsItem(
                    date=bucket_date.isoformat(),
                    calls=row.calls if row else 0,
                    completed=int(row.completed) if row else 0,
                    errors=int(row.errors) if row else 0,
                    duration=int(row.duration) if row else 0,
                    cost=self._to_int(row.cost) if row else 0,
                    currency=currency,
                )
            )

        return AnalyticsCallsResponse(
            items=items,
            granularity=granularity,
            start_date=start_date,
            end_date=end_date,
        )

    async def get_assistants_analytics(
        self,
        workspace_id: UUID,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> AnalyticsAssistantsResponse:
        if not end_date:
            end_date = current_business_time().date()  # anchor the default range on the LOCAL calendar
        if not start_date:
            start_date = end_date - timedelta(days=30)

        query = (
            select(
                Assistant.id.label("assistant_id"),
                Assistant.name.label("name"),
                func.count(Call.id).label("total_calls"),
                func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed_calls"),
                func.sum(case((Call.status == CallStatusEnum.ERROR, 1), else_=0)).label("error_calls"),
                func.coalesce(func.sum(Call.duration), 0).label("total_duration"),
                func.coalesce(func.sum(Call.billed_cost), 0).label("total_cost"),
                func.avg(Call.sentiment_score).label("avg_sentiment_score"),
            )
            .join(Call, Call.assistant_id == Assistant.id)
            .where(Assistant.workspace_id == workspace_id)
            .where(Call.workspace_id == workspace_id)
            .where(Call.created_at >= local_day_start(start_date, CONFIG.TIMEZONE))
            .where(Call.created_at < local_day_end(end_date, CONFIG.TIMEZONE))
            .group_by(Assistant.id, Assistant.name)
            .order_by(func.count(Call.id).desc())
        )

        result = await self.db.execute(query)
        rows = result.all()
        currency = await self._get_workspace_currency(workspace_id)

        items = []
        for row in rows:
            total_calls = row.total_calls or 0
            completed_calls = int(row.completed_calls or 0)
            total_duration = int(row.total_duration or 0)
            total_cost = self._to_int(row.total_cost)

            items.append(
                AnalyticsAssistantItem(
                    assistant_id=row.assistant_id,
                    name=row.name,
                    total_calls=total_calls,
                    completed_calls=completed_calls,
                    error_calls=int(row.error_calls or 0),
                    success_rate=round((completed_calls / total_calls * 100), 1) if total_calls > 0 else 0.0,
                    total_duration=total_duration,
                    avg_duration=round(total_duration / completed_calls, 1) if completed_calls > 0 else 0.0,
                    total_cost=total_cost,
                    avg_cost=(total_cost // completed_calls) if completed_calls > 0 else 0,
                    currency=currency,
                    avg_sentiment_score=round(self._to_float(row.avg_sentiment_score), 2)
                    if row.avg_sentiment_score
                    else None,
                )
            )

        return AnalyticsAssistantsResponse(
            items=items,
            start_date=start_date,
            end_date=end_date,
        )

    @staticmethod
    def _generate_date_buckets(
        start_date: date,
        end_date: date,
        granularity: GranularityEnum,
    ) -> list[date | datetime]:
        buckets: list[date | datetime] = []

        match granularity:
            case GranularityEnum.HOUR:
                current = datetime(start_date.year, start_date.month, start_date.day, tzinfo=UTC)
                end = datetime(end_date.year, end_date.month, end_date.day, 23, 0, tzinfo=UTC)
                while current <= end:
                    buckets.append(current)
                    current += timedelta(hours=1)

            case GranularityEnum.DAY:
                current = start_date
                while current <= end_date:
                    buckets.append(current)
                    current += timedelta(days=1)

            case GranularityEnum.WEEK:
                current = start_date - timedelta(days=start_date.weekday())
                while current <= end_date:
                    buckets.append(current)
                    current += timedelta(weeks=1)

            case GranularityEnum.MONTH:
                current = start_date.replace(day=1)
                while current <= end_date:
                    buckets.append(current)
                    if current.month == 12:
                        current = current.replace(year=current.year + 1, month=1)
                    else:
                        current = current.replace(month=current.month + 1)

        return buckets

    @staticmethod
    def _get_date_format(granularity: GranularityEnum) -> str:
        match granularity:
            case GranularityEnum.HOUR:
                return "YYYY-MM-DD HH24:00"
            case GranularityEnum.DAY:
                return "YYYY-MM-DD"
            case GranularityEnum.WEEK:
                return 'IYYY-"W"IW'  # ISO week format
            case GranularityEnum.MONTH:
                return "YYYY-MM"

    @staticmethod
    def _format_date_for_period(d: date | datetime, granularity: GranularityEnum) -> str:
        match granularity:
            case GranularityEnum.HOUR:
                return d.strftime("%Y-%m-%d %H:00")
            case GranularityEnum.DAY:
                return d.strftime("%Y-%m-%d")
            case GranularityEnum.WEEK:
                return f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}"
            case GranularityEnum.MONTH:
                return d.strftime("%Y-%m")


async def get_analytics_service(db: AsyncSession = Depends(get_db)) -> AnalyticsService:
    return AnalyticsService(db)
