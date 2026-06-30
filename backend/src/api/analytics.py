import logging
from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter, Query

from src.dependencies import AnalyticsSvc, WorkspaceMember
from src.schemas.analytics import (
    AnalyticsAssistantsResponse,
    AnalyticsCallsResponse,
    AnalyticsSummary,
    GranularityEnum,
)
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/calls")
async def get_calls_analytics(
    ws: WorkspaceMember,
    analytics_service: AnalyticsSvc,
    start_date: date | None = Query(None, description="Start date (inclusive)"),
    end_date: date | None = Query(None, description="End date (inclusive)"),
    assistant_id: UUID | None = Query(None, description="Filter by assistant ID"),
    granularity: GranularityEnum = Query(GranularityEnum.DAY, description="Time granularity"),
) -> AnalyticsCallsResponse:
    """
    Возвращает временной ряд метрик звонков за период с указанной дискретностью
    (час/день/неделя/месяц). Если даты не заданы, используется диапазон по
    умолчанию, зависящий от `granularity`.
    """
    if not end_date:
        end_date = utcnow().date()

    # Set appropriate date range based on granularity if not specified.
    if not start_date:
        match granularity:
            case GranularityEnum.HOUR:
                start_date = end_date - timedelta(days=1)
            case GranularityEnum.DAY:
                start_date = end_date - timedelta(days=6)  # 7 days including today
            case GranularityEnum.WEEK:
                start_date = end_date - timedelta(weeks=4)
            case GranularityEnum.MONTH:
                start_date = end_date - timedelta(days=90)

    return await analytics_service.get_calls_analytics(
        workspace_id=ws.workspace_id,
        start_date=start_date,
        end_date=end_date,
        assistant_id=assistant_id,
        granularity=granularity,
    )


@router.get("/assistants")
async def get_assistants_analytics(
    ws: WorkspaceMember,
    analytics_service: AnalyticsSvc,
    start_date: date | None = Query(None, description="Start date (inclusive)"),
    end_date: date | None = Query(None, description="End date (inclusive)"),
) -> AnalyticsAssistantsResponse:
    """
    Возвращает разбивку метрик по ассистентам за период: число звонков,
    средняя длительность, успех, стоимость. По умолчанию — последние 30 дней.
    """
    if not end_date:
        end_date = utcnow().date()

    if not start_date:
        start_date = end_date - timedelta(days=30)

    return await analytics_service.get_assistants_analytics(
        workspace_id=ws.workspace_id,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/summary")
async def get_analytics_summary(
    ws: WorkspaceMember,
    analytics_service: AnalyticsSvc,
    start_date: date | None = Query(None, description="Start date (inclusive)"),
    end_date: date | None = Query(None, description="End date (inclusive)"),
    assistant_id: UUID | None = Query(None, description="Filter by assistant ID"),
) -> AnalyticsSummary:
    """Сводные показатели за период: всего звонков, длительность, процент успеха, стоимость, тональность. Без дат — за всё время."""
    return await analytics_service.get_summary(
        workspace_id=ws.workspace_id,
        start_date=start_date,
        end_date=end_date,
        assistant_id=assistant_id,
    )
