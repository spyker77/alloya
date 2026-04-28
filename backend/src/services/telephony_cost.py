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
        logger.warning("PhoneNumber rows missing or lacking provider: %s", sorted(missing))
        for pid in missing:
            result[pid] = TelephonyProviderEnum.TWILIO

    return result


async def _fetch_voice_price(provider: TelephonyProviderEnum, call_sid: str) -> float | None:
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return await _fetch_twilio_call_price(call_sid)
        case TelephonyProviderEnum.VOXIMPLANT:
            return await _fetch_voximplant_call_price(call_sid)


async def _fetch_sms_price(provider: TelephonyProviderEnum, message_sid: str) -> float | None:
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return await _fetch_twilio_sms_price(message_sid)
        case TelephonyProviderEnum.VOXIMPLANT:
            # Voximplant has no per-message SMS pricing endpoint; None marks "skipped" for retry.
            return None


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
    # Today Call.call_sid for VI is media_session_access_url, not call_session_history_id —
    # so this lookup misses live calls and returns None (reconciler retries later).
    # Will start working as-is once Call.call_sid carries the history ID.
    try:
        record = await get_call_manager().get_call_history(call_sid)
    except Exception as e:
        logger.warning("Voximplant GetCallHistory failed for sid=%s: %s", call_sid, e)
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
        logger.warning("Voximplant returned non-numeric cost for sid=%s: %r", call_sid, cost)
        return None


async def _fetch_twilio_sms_price(message_sid: str) -> float | None:
    client = get_twilio_client()
    message = await client.messages(message_sid).fetch_async()
    if message.price is None:
        return None

    price = abs(float(message.price))
    if message.price_unit and message.price_unit.upper() != "USD":
        logger.warning(f"Twilio message {message_sid} billed in {message.price_unit}, not USD")

    return price


class TelephonyCostReconciler:
    BATCH_SIZE = 100  # respect Twilio's ~100 req/min limit
    LOOKBACK_HOURS = 24  # Twilio populates price within minutes

    async def reconcile(self) -> dict[str, int]:
        stats = {"voice_recorded": 0, "voice_skipped": 0, "sms_recorded": 0, "sms_skipped": 0}

        await self._reconcile_voice(stats)
        await self._reconcile_sms(stats)

        if stats["voice_recorded"] or stats["sms_recorded"]:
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

                await CostService.record_telephony(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=CostCategoryEnum.TELEPHONY_VOICE,
                    provider=provider,
                    amount=price,
                    detail={"call_sid": call_sid},
                )
                stats["voice_recorded"] += 1

            except Exception as e:
                logger.warning(f"Failed to fetch voice price for call {call_id} (sid={call_sid}): {e}")
                stats["voice_skipped"] += 1

    async def _reconcile_sms(self, stats: dict[str, int]) -> None:
        cutoff = utcnow() - timedelta(hours=self.LOOKBACK_HOURS)

        async with db_context() as db:
            query = (
                select(Call)
                .options(load_only(Call.id, Call.workspace_id, Call.sms_sids, Call.phone_number_id))
                .where(
                    Call.sms_sids.is_not(None),
                    Call.ended_at >= cutoff,
                )
                .limit(self.BATCH_SIZE)
            )
            result = await db.execute(query)
            calls = list(result.scalars().all())

            if not calls:
                return

            call_ids = [c.id for c in calls]
            existing_result = await db.execute(
                select(CostEvent.call_id, CostEvent.detail).where(
                    CostEvent.category == CostCategoryEnum.TELEPHONY_SMS,
                    CostEvent.call_id.in_(call_ids),
                )
            )

            recorded_sids: set[str] = set()
            for _, detail in existing_result.all():
                if detail and isinstance(detail, dict):
                    sid = detail.get("message_sid")
                    if sid:
                        recorded_sids.add(sid)

            providers = await _resolve_providers(db, [c.phone_number_id for c in calls])
            sms_work = [
                (call.id, call.workspace_id, sid, providers[call.phone_number_id])
                for call in calls
                if call.sms_sids
                for sid in call.sms_sids
                if sid not in recorded_sids
            ]

        for call_id, workspace_id, sid, provider in sms_work:
            try:
                price = await _fetch_sms_price(provider, sid)

                if price is None:
                    stats["sms_skipped"] += 1
                    continue

                await CostService.record_telephony(
                    workspace_id=workspace_id,
                    call_id=call_id,
                    category=CostCategoryEnum.TELEPHONY_SMS,
                    provider=provider,
                    amount=price,
                    detail={"message_sid": sid},
                )
                stats["sms_recorded"] += 1

            except Exception as e:
                logger.warning(f"Failed to fetch SMS price for call {call_id} (sid={sid}): {e}")
                stats["sms_skipped"] += 1
