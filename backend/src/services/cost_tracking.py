import asyncio
import logging
from dataclasses import dataclass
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
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

COST_PRECISION = 6
FX_LOOKUP_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class VendorSpend:
    category: str
    currency: CurrencyEnum
    amount_minor: int | None
    proxy_amount_minor: int | None
    estimated_events: int
    unknown_events: int
    unclassified_events: int


class CostService:
    @staticmethod
    async def _usd_to_rub_or_none(category: CostCategoryEnum) -> float | None:
        try:
            async with asyncio.timeout(FX_LOOKUP_TIMEOUT_SECONDS):
                return await get_usd_to_rub()
        except Exception:
            logger.warning(f"FX rate unavailable; {category.value} retains its provider currency without conversion")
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

            provider_currency = MODEL_REGISTRY[model].currency
            billed_in_rub = provider_currency is CurrencyEnum.RUB
            usd_to_rub = (
                await CostService._usd_to_rub_or_none(category)
                if provider_currency in (CurrencyEnum.RUB, CurrencyEnum.USD)
                else None
            )
            currency = provider_currency
            amount = cost
            if provider_currency is CurrencyEnum.USD and usd_to_rub is not None:
                amount, currency = cost * usd_to_rub, CurrencyEnum.RUB
            detail: dict = {
                **(extra_detail or {}),
                "usage": serialize_units(units),
                "provider_amount": cost,
                "provider_currency": provider_currency.value,
                "estimated": True,
                "cost_known": True,
                "priced_at": utcnow().isoformat(),
            }
            if usd_to_rub is not None and provider_currency in (CurrencyEnum.RUB, CurrencyEnum.USD):
                detail["provider_cost_usd"] = round(cost / usd_to_rub if billed_in_rub else cost, COST_PRECISION)
                detail["usd_to_rub"] = usd_to_rub

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(amount * 100),
                currency=currency,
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

            usd_to_rub = await CostService._usd_to_rub_or_none(category)
            merged_detail = {
                **(detail or {}),
                "provider_amount": amount_usd,
                "provider_currency": CurrencyEnum.USD.value,
                "provider_cost_usd": round(amount_usd, COST_PRECISION),
            }
            if usd_to_rub is not None:
                merged_detail["usd_to_rub"] = usd_to_rub

            stmt = (
                pg_insert(CostEvent)
                .values(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=category,
                    amount_minor=round(amount_usd * (usd_to_rub or 1) * 100),
                    currency=CurrencyEnum.RUB if usd_to_rub is not None else CurrencyEnum.USD,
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
    async def record_estimate(
        workspace_id: UUID,
        call_id: UUID | None,
        category: CostCategoryEnum,
        source: str,
        amount: float | None,
        currency: CurrencyEnum,
        detail: dict,
    ) -> bool:
        if amount is not None and amount < 0:
            raise ValueError("Estimated vendor cost cannot be negative")
        stmt = (
            pg_insert(CostEvent)
            .values(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(amount * 100) if amount is not None else 0,
                currency=currency,
                source=source,
                detail={
                    **detail,
                    "provider_amount": amount,
                    "provider_currency": currency.value,
                    "estimated": True,
                    "cost_known": amount is not None,
                    "reconciled_zero": amount == 0,
                    "priced_at": utcnow().isoformat(),
                },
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
    ) -> list[VendorSpend]:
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
                select(
                    CostEvent.category,
                    CostEvent.currency,
                    func.coalesce(func.sum(CostEvent.amount_minor), 0),
                    func.count().filter(CostEvent.detail["estimated"].as_boolean().is_(True)),
                    func.count().filter(CostEvent.detail["cost_known"].as_boolean().is_(False)),
                    func.count().filter(CostEvent.detail["estimated"].as_boolean().is_(None)),
                    func.count(),
                )
                .where(*filters)
                .group_by(CostEvent.category, CostEvent.currency)
                .order_by(CostEvent.category, CostEvent.currency)
            )
            spending = []
            for category, currency, amount, estimated, unknown, unclassified, count in result.all():
                rental = category == CostCategoryEnum.PHONE_NUMBER_RENTAL.value
                spending.append(
                    VendorSpend(
                        category,
                        currency,
                        None if rental else int(amount),
                        int(amount) if rental else None,
                        estimated,
                        count if rental else unknown,
                        unclassified,
                    )
                )
            return spending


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
            currency=CONFIG.DEFAULT_CURRENCY,
            source=source,
            detail={"phone_id": str(phone_id), "reason": reason, **(extra_detail or {})},
        )
    )
