import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import DEFAULT_TELEPHONY_PROVIDER, CallStatusEnum, TelephonyProviderEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_call_manager
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.cost_tracking import CostService
from src.services.exolve_pricing import exolve_call_cost_rub
from src.services.fx import get_usd_to_rub
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

EXOLVE_COST_SOURCE = "exolve"


async def _resolve_providers(
    db: AsyncSession,
    phone_number_ids: list[UUID | None],
) -> dict[UUID | None, TelephonyProviderEnum]:
    # phone_number_id is None → platform-owned (test/demo) dialed over our own media edge; unknown IDs too.
    result: dict[UUID | None, TelephonyProviderEnum] = {None: DEFAULT_TELEPHONY_PROVIDER}

    unique_ids = {pid for pid in phone_number_ids if pid is not None}
    if not unique_ids:
        return result

    rows = await db.execute(select(PhoneNumber.id, PhoneNumber.provider).where(PhoneNumber.id.in_(unique_ids)))
    for pid, provider in rows.all():
        result[pid] = provider or DEFAULT_TELEPHONY_PROVIDER

    missing = unique_ids - result.keys()
    if missing:
        logger.warning(f"PhoneNumber rows missing or lacking provider: {sorted(missing)}")
        for pid in missing:
            result[pid] = DEFAULT_TELEPHONY_PROVIDER

    return result


async def _voice_cost(
    provider: TelephonyProviderEnum,
    call_sid: str,
    called_number: str,
    duration_seconds: int,
) -> tuple[float | None, str, dict]:
    if provider == TelephonyProviderEnum.LIVEKIT:
        cost_rub = exolve_call_cost_rub(called_number, duration_seconds)
        if cost_rub <= 0:
            return None, EXOLVE_COST_SOURCE, {}
        usd_to_rub = await get_usd_to_rub()
        detail = {"called_number": called_number, "duration_s": duration_seconds, "cost_rub": cost_rub}
        return cost_rub / usd_to_rub, EXOLVE_COST_SOURCE, detail

    price = await _fetch_voice_price(provider, call_sid)
    return price, provider.value, {"call_sid": call_sid}


async def _fetch_voice_price(provider: TelephonyProviderEnum, call_sid: str) -> float | None:
    match provider:
        case TelephonyProviderEnum.VOXIMPLANT:
            return await _fetch_voximplant_call_price(call_sid)
        case _:
            raise ValueError(f"No voice-price fetch for telephony provider {provider!r}")


async def _fetch_voximplant_call_price(call_sid: str) -> float | None:
    try:
        record = await get_call_manager().get_call_history(call_sid)
    except Exception as e:
        logger.warning(f"Voximplant GetCallHistory failed for sid={call_sid}: {e}")
        return None

    if record is None:
        return None

    cost = record.get("cost")
    if cost is None:
        return None

    # VI cost is a numeric string in account currency (RUB). Sign is meaningless to us.
    try:
        return abs(float(cost))
    except TypeError, ValueError:
        logger.warning(f"Voximplant returned non-numeric cost for sid={call_sid}: {cost!r}")
        return None


class TelephonyCostReconciler:
    BATCH_SIZE = 100  # one DB batch per run; also stays under provider API rate limits when a fetch is needed
    LOOKBACK_HOURS = 24  # reconcile only recently-ended calls; cost lands within minutes, 24h covers retries

    async def reconcile(self) -> dict[str, int]:
        stats = {"voice_recorded": 0, "voice_skipped": 0}

        await self._reconcile_voice(stats)

        if stats["voice_recorded"]:
            logger.info(f"Telephony cost reconciliation: {stats}")

        return stats

    async def _reconcile_voice(self, stats: dict[str, int]) -> None:
        cutoff = utcnow() - timedelta(hours=self.LOOKBACK_HOURS)

        async with db_context() as db:
            query = (
                select(Call)
                .options(
                    load_only(
                        Call.id,
                        Call.workspace_id,
                        Call.call_sid,
                        Call.phone_number_id,
                        Call.called_number,
                        Call.duration,
                    )
                )
                .where(
                    Call.status == CallStatusEnum.COMPLETED,
                    Call.call_sid.is_not(None),
                    Call.ended_at >= cutoff,
                    Call.id.not_in(
                        select(CostEvent.call_id).where(
                            CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE,
                            CostEvent.call_id.is_not(None),
                        )
                    ),
                )
                .limit(self.BATCH_SIZE)
            )
            result = await db.execute(query)
            calls = list(result.scalars().all())
            providers = await _resolve_providers(db, [c.phone_number_id for c in calls])
            call_data = [
                (
                    call.id,
                    call.workspace_id,
                    call.call_sid,
                    call.called_number,
                    call.duration,
                    providers[call.phone_number_id],
                )
                for call in calls
            ]

        for call_id, workspace_id, call_sid, called_number, duration, provider in call_data:
            try:
                amount_usd, source, detail = await _voice_cost(provider, call_sid, called_number, duration)

                if amount_usd is None:
                    stats["voice_skipped"] += 1
                    continue

                await CostService.record_external_usd(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=CostCategoryEnum.TELEPHONY_VOICE,
                    source=source,
                    amount_usd=amount_usd,
                    detail=detail,
                )
                stats["voice_recorded"] += 1

            except Exception as e:
                logger.warning(f"Failed to fetch voice price for call {call_id} (sid={call_sid}): {e}")
                stats["voice_skipped"] += 1
