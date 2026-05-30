import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallStatusEnum, TelephonyProviderEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_call_manager
from src.infrastructure.twilio import get_twilio_client
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


async def _resolve_providers(
    db: AsyncSession, phone_number_ids: list[UUID | None]
) -> dict[UUID | None, TelephonyProviderEnum]:
    # phone_number_id is None → platform-owned (test/demo) → Twilio. Unknown IDs also Twilio.
    result: dict[UUID | None, TelephonyProviderEnum] = {None: TelephonyProviderEnum.TWILIO}

    unique_ids = {pid for pid in phone_number_ids if pid is not None}
    if not unique_ids:
        return result

    rows = await db.execute(select(PhoneNumber.id, PhoneNumber.provider).where(PhoneNumber.id.in_(unique_ids)))
    for pid, provider in rows.all():
        result[pid] = provider or TelephonyProviderEnum.TWILIO

    missing = unique_ids - result.keys()
    if missing:
        logger.warning(f"PhoneNumber rows missing or lacking provider: {sorted(missing)}")
        for pid in missing:
            result[pid] = TelephonyProviderEnum.TWILIO

    return result


async def _fetch_voice_price(provider: TelephonyProviderEnum, call_sid: str) -> float | None:
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return await _fetch_twilio_call_price(call_sid)
        case TelephonyProviderEnum.VOXIMPLANT:
            return await _fetch_voximplant_call_price(call_sid)


async def _fetch_twilio_call_price(call_sid: str) -> float | None:
    client = get_twilio_client()
    twilio_call = await client.calls(call_sid).fetch_async()
    if twilio_call.price is None:
        return None

    price = abs(float(twilio_call.price))
    if twilio_call.price_unit and twilio_call.price_unit.upper() != "USD":
        logger.warning(f"Twilio call {call_sid} billed in {twilio_call.price_unit}, not USD")

    return price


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
    BATCH_SIZE = 100  # respect Twilio's ~100 req/min limit
    LOOKBACK_HOURS = 24  # Twilio populates price within minutes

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
                .options(load_only(Call.id, Call.workspace_id, Call.call_sid, Call.phone_number_id))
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
            call_data = [(call.id, call.workspace_id, call.call_sid, providers[call.phone_number_id]) for call in calls]

        for call_id, workspace_id, call_sid, provider in call_data:
            try:
                price = await _fetch_voice_price(provider, call_sid)

                if price is None:
                    stats["voice_skipped"] += 1
                    continue

                await CostService.record_external_usd(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=CostCategoryEnum.TELEPHONY_VOICE,
                    source=provider,
                    amount_usd=price,
                    detail={"call_sid": call_sid},
                )
                stats["voice_recorded"] += 1

            except Exception as e:
                logger.warning(f"Failed to fetch voice price for call {call_id} (sid={call_sid}): {e}")
                stats["voice_skipped"] += 1
