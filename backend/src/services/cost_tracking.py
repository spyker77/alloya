import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select

from src.ai.models import compute_chat_cost
from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent

logger = logging.getLogger(__name__)

COST_PRECISION = 6

# Approximate USD → RUB rate for converting provider costs (update periodically).
USD_TO_RUB: float = 77.0

# Knowledge processing costs (USD per page — converted to RUB in CostService).
MISTRAL_OCR_COST_PER_PAGE = 0.002  # $2 per 1,000 pages
LLAMAPARSE_COST_PER_PAGE = 0.00375  # $3.75 per 1,000 pages (3 credits x $1.25/1k)
FIRECRAWL_COST_PER_PAGE = 0.00633  # $19 / 3,000 credits (Hobby tier), 1 credit per crawled page


class CostService:
    # Records provider COGS. Each method opens its own session, commits independently,
    # and swallows exceptions — caller is never blocked.

    @staticmethod
    async def record_realtime_tokens(workspace_id: UUID, call_id: UUID | None, cost_details: dict, model: str) -> None:
        try:
            # KeyError → pricing contract drift; log surfaces the missing field.
            provider_total = cost_details["price_total_usd"]
            tokens = cost_details["tokens"]
            if provider_total <= 0:
                total_tok = sum(tokens[k] for k in ("input_text", "input_audio", "output_text", "output_audio"))
                if total_tok > 0:
                    logger.warning(f"Zero cost for {model} despite {total_tok} tokens — check MODEL_REGISTRY pricing")
                return

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=CostCategoryEnum.REALTIME_TOKENS,
                amount_minor=round(provider_total * USD_TO_RUB * 100),
                currency=CurrencyEnum.RUB,
                source=model,
                detail={
                    "tokens": cost_details.get("tokens"),
                    "provider_cost_usd": round(provider_total, COST_PRECISION),
                    "text_cost_usd": cost_details.get("price_text_usd"),
                    "audio_cost_usd": cost_details.get("price_audio_usd"),
                    "usd_to_rub": USD_TO_RUB,
                },
            )

            async with db_context() as db:
                db.add(cost_event)
                await db.commit()
        except Exception as e:
            logger.warning(f"Failed to record realtime token cost for call {call_id}: {e}")

    @staticmethod
    async def record_chat_completion(
        workspace_id: UUID,
        call_id: UUID | None,
        category: CostCategoryEnum,
        model: str,
        input_tokens: int,
        output_tokens: int = 0,
        extra_detail: dict | None = None,
    ) -> None:
        try:
            cost = compute_chat_cost(model, input_tokens, output_tokens)
            if cost <= 0:
                if input_tokens > 0 or output_tokens > 0:
                    logger.warning(
                        f"Zero cost for {model} ({category.value}) despite "
                        f"{input_tokens}+{output_tokens} tokens — check MODEL_REGISTRY pricing"
                    )
                return

            detail: dict = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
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
    async def record_telephony(
        workspace_id: UUID,
        call_id: UUID | None,
        category: CostCategoryEnum,
        provider: str,
        amount: float,
        detail: dict | None = None,
    ) -> None:
        # Amount in USD; persisted in RUB.
        try:
            if amount <= 0:
                return

            merged_detail = {"provider_cost_usd": round(amount, COST_PRECISION), "usd_to_rub": USD_TO_RUB}
            if detail:
                merged_detail.update(detail)

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=call_id,
                category=category,
                amount_minor=round(amount * USD_TO_RUB * 100),
                currency=CurrencyEnum.RUB,
                source=provider,
                detail=merged_detail,
            )

            async with db_context() as db:
                db.add(cost_event)
                await db.commit()
        except Exception as e:
            logger.warning(f"Failed to record {category.value} cost for call {call_id}: {e}")

    @staticmethod
    async def record_knowledge_cost(
        workspace_id: UUID,
        category: CostCategoryEnum,
        provider: str,
        amount: float,
        detail: dict | None = None,
    ) -> None:
        # Amount in USD; persisted in RUB.
        try:
            if amount <= 0:
                return

            merged_detail = {"provider_cost_usd": round(amount, COST_PRECISION), "usd_to_rub": USD_TO_RUB}
            if detail:
                merged_detail.update(detail)

            cost_event = CostEvent(
                workspace_id=workspace_id,
                call_id=None,
                category=category,
                amount_minor=round(amount * USD_TO_RUB * 100),
                currency=CurrencyEnum.RUB,
                source=provider,
                detail=merged_detail,
            )

            async with db_context() as db:
                db.add(cost_event)
                await db.commit()
        except Exception as e:
            logger.warning(f"Failed to record {category.value} cost for workspace {workspace_id}: {e}")

    @staticmethod
    async def aggregate_workspace_costs(
        workspace_id: UUID,
        period_start: datetime | None = None,
        period_end: datetime | None = None,
    ) -> dict[str, int]:
        # Internal margin helper. Covers call-scoped (realtime/telephony) and
        # workspace-scoped (knowledge/embeddings, call_id IS NULL) costs. Amounts in
        # kopecks (minor units) — display layer divides by 100 for RUB.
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
