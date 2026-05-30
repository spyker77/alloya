import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from src.ai.models import Unit, price_usage, serialize_units
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent

logger = logging.getLogger(__name__)

COST_PRECISION = 6

# Stored per cost_event so the FX rate that priced each row is recoverable.
USD_TO_RUB: float = CONFIG.USD_TO_RUB


class CostService:
    @staticmethod
    async def record_cost(
        workspace_id: UUID,
        call_id: UUID | None,
        category: CostCategoryEnum,
        model: str,
        units: dict[Unit, float],
        extra_detail: dict | None = None,
    ) -> None:
        try:
            cost = price_usage(model, units)
            if cost <= 0:
                if any(qty > 0 for qty in units.values()):
                    logger.warning(
                        f"Zero cost for {model} ({category.value}) despite usage — check MODEL_REGISTRY rates"
                    )
                return

            detail: dict = {
                "usage": serialize_units(units),
                "provider_cost_usd": round(cost, COST_PRECISION),
                "usd_to_rub": USD_TO_RUB,
            }
            if extra_detail:
                detail.update(extra_detail)

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(cost * USD_TO_RUB * 100),
                currency=CurrencyEnum.RUB,
                source=model,
                detail=detail,
            )

            async with db_context() as db:
                db.add(cost_event)
                await db.commit()
        except Exception as e:
            logger.warning(f"Failed to record {category.value} cost for call {call_id}: {e}")

    @staticmethod
    async def record_chat_completion(
        workspace_id: UUID,
        call_id: UUID | None,
        category: CostCategoryEnum,
        model: str,
        input_tokens: int,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        extra_detail: dict | None = None,
    ) -> None:
        await CostService.record_cost(
            workspace_id,
            call_id,
            category,
            model,
            {
                Unit.INPUT_TEXT_TOKEN: max(0, input_tokens - cached_tokens),
                Unit.CACHED_INPUT_TEXT_TOKEN: cached_tokens,
                Unit.OUTPUT_TEXT_TOKEN: output_tokens,
            },
            extra_detail,
        )

    @staticmethod
    async def record_external_usd(
        workspace_id: UUID,
        category: CostCategoryEnum,
        source: str,
        amount_usd: float,
        call_id: UUID | None = None,
        detail: dict | None = None,
    ) -> None:
        # Partial-unique indexes (migration 77a8e4e7f756) reject double-inserts → IntegrityError = no-op.
        try:
            if amount_usd <= 0:
                return

            merged_detail = {"provider_cost_usd": round(amount_usd, COST_PRECISION), "usd_to_rub": USD_TO_RUB}
            if detail:
                merged_detail.update(detail)

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(amount_usd * USD_TO_RUB * 100),
                currency=CurrencyEnum.RUB,
                source=source,
                detail=merged_detail,
            )

            async with db_context() as db:
                db.add(cost_event)
                # Explicit flush forces INSERT here so IntegrityError fires inside our catch.
                try:
                    await db.flush()
                except IntegrityError:
                    # Expected under reconciler cron overlap.
                    await db.rollback()
                    sid = (detail or {}).get("message_sid") or (detail or {}).get("call_sid")
                    logger.info(f"Skipping duplicate {category.value} cost for call {call_id} ({source}, sid={sid})")
                    return
                await db.commit()
        except Exception as e:
            scope = f"call {call_id}" if call_id else f"workspace {workspace_id}"
            logger.warning(f"Failed to record {category.value} cost for {scope}: {e}")

    @staticmethod
    async def aggregate_workspace_costs(
        workspace_id: UUID,
        period_start: datetime | None = None,
        period_end: datetime | None = None,
    ) -> dict[str, int]:
        # Amounts in kopecks; display layer divides by 100 for RUB.
        filters = [CostEvent.workspace_id == workspace_id]
        if period_start is not None:
            filters.append(CostEvent.created_at >= period_start)
        if period_end is not None:
            filters.append(CostEvent.created_at < period_end)

        async with db_context() as db:
            result = await db.execute(
                select(CostEvent.category, func.coalesce(func.sum(CostEvent.amount_minor), 0))
                .where(*filters)
                .group_by(CostEvent.category)
            )
            return {category: int(total) for category, total in result.all()}
