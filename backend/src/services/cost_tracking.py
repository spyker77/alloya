import asyncio
import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.models import MODEL_REGISTRY, Unit, price_usage, serialize_units
from src.config import CONFIG
from src.enums.billing import VENDOR_SPEND_CATEGORIES, CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent
from src.services.fx import get_usd_to_rub

logger = logging.getLogger(__name__)

COST_PRECISION = 6
FX_LOOKUP_TIMEOUT_SECONDS = 2.0


class CostService:
    @staticmethod
    async def _usd_to_rub_or_none(category: CostCategoryEnum) -> float | None:
        try:
            async with asyncio.timeout(FX_LOOKUP_TIMEOUT_SECONDS):
                return await get_usd_to_rub()
        except Exception:
            logger.warning(f"FX rate unavailable; {category.value} keeps its RUB amount without the USD detail")
            return None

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

            billed_in_rub = MODEL_REGISTRY[model].currency is CurrencyEnum.RUB
            usd_to_rub = await CostService._usd_to_rub_or_none(category)
            if usd_to_rub is None and not billed_in_rub:
                logger.warning(f"FX rate unavailable; cannot convert {model} ({category.value}) to RUB — not recorded")
                return
            cost_rub = cost if billed_in_rub else cost * usd_to_rub
            detail: dict = {"usage": serialize_units(units)}
            if usd_to_rub is not None:
                detail["provider_cost_usd"] = round(cost / usd_to_rub if billed_in_rub else cost, COST_PRECISION)
                detail["usd_to_rub"] = usd_to_rub
            if extra_detail:
                detail.update(extra_detail)

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(cost_rub * 100),
                currency=CONFIG.DEFAULT_CURRENCY,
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
        tool_tokens: int = 0,
        file_search_requests: int = 0,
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
                Unit.TOOL_TEXT_TOKEN: tool_tokens,
                Unit.FILE_SEARCH_REQUEST: file_search_requests,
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
    ) -> bool:
        try:
            if amount_usd <= 0:
                return False

            usd_to_rub = await get_usd_to_rub()
            merged_detail = {"provider_cost_usd": round(amount_usd, COST_PRECISION), "usd_to_rub": usd_to_rub}
            if detail:
                merged_detail.update(detail)

            stmt = (
                pg_insert(CostEvent)
                .values(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=category,
                    amount_minor=round(amount_usd * usd_to_rub * 100),
                    currency=CONFIG.DEFAULT_CURRENCY,
                    source=source,
                    detail=merged_detail,
                )
                .on_conflict_do_nothing()
            )

            async with db_context() as db:
                result = await db.execute(stmt)
                await db.commit()
                if result.rowcount:
                    return True
                sid = (detail or {}).get("message_sid") or (detail or {}).get("call_sid")
                logger.info(f"Skipping duplicate {category.value} cost for call {call_id} ({source}, sid={sid})")
                return False
        except Exception as e:
            scope = f"call {call_id}" if call_id else f"workspace {workspace_id}"
            logger.warning(f"Failed to record {category.value} cost for {scope}: {e}")
            return False

    @staticmethod
    async def record_reconciled_zero(
        workspace_id: UUID,
        call_id: UUID,
        category: CostCategoryEnum,
        source: str,
        detail: dict,
    ) -> bool:
        stmt = (
            pg_insert(CostEvent)
            .values(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=0,
                currency=CONFIG.DEFAULT_CURRENCY,
                source=source,
                detail={**detail, "reconciled_zero": True},
            )
            .on_conflict_do_nothing()
        )
        async with db_context() as db:
            result = await db.execute(stmt)
            await db.commit()
        return bool(result.rowcount)

    @staticmethod
    async def vendor_spend_by_category(
        workspace_id: UUID,
        period_start: datetime | None = None,
        period_end: datetime | None = None,
    ) -> dict[str, int]:
        filters = [
            CostEvent.workspace_id == workspace_id,
            CostEvent.category.in_([c.value for c in VENDOR_SPEND_CATEGORIES]),
        ]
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


def record_rental_cost(
    db: AsyncSession,
    workspace_id: UUID,
    phone_id: UUID,
    amount_minor: int,
    reason: str,
    source: str | None,
    extra_detail: dict | None = None,
) -> None:
    db.add(
        CostEvent(
            workspace_id=workspace_id,
            category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
            amount_minor=amount_minor,
            currency=CurrencyEnum.RUB,
            source=source,
            detail={"phone_id": str(phone_id), "reason": reason, **(extra_detail or {})},
        )
    )
