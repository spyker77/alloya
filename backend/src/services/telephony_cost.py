import logging
from datetime import timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import (
    DEFAULT_TELEPHONY_PROVIDER,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    TelephonyProviderEnum,
)
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.cost_tracking import CostService
from src.services.exolve_pricing import exolve_call_cost_rub
from src.services.fx import get_usd_to_rub
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

EXOLVE_COST_SOURCE = "exolve"


class PhoneRoute(NamedTuple):
    provider: TelephonyProviderEnum
    source: PhoneNumberSourceEnum | None  # None → platform-owned (test/demo), no phone row


async def _resolve_providers(
    db: AsyncSession,
    phone_number_ids: list[UUID | None],
) -> dict[UUID | None, PhoneRoute]:
    # phone_number_id is None → platform-owned (test/demo) dialed over our own media edge; unknown IDs too.
    result: dict[UUID | None, PhoneRoute] = {None: PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)}

    unique_ids = {pid for pid in phone_number_ids if pid is not None}
    if not unique_ids:
        return result

    rows = await db.execute(
        select(PhoneNumber.id, PhoneNumber.provider, PhoneNumber.source).where(PhoneNumber.id.in_(unique_ids))
    )
    for pid, provider, source in rows.all():
        result[pid] = PhoneRoute(provider or DEFAULT_TELEPHONY_PROVIDER, source)

    missing = unique_ids - result.keys()
    if missing:
        logger.warning(f"PhoneNumber rows missing or lacking provider: {sorted(missing)}")
        for pid in missing:
            result[pid] = PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)

    return result


async def _voice_cost(
    provider: TelephonyProviderEnum,
    called_number: str,
    duration_seconds: int,
) -> tuple[float | None, str, dict]:
    if provider != TelephonyProviderEnum.LIVEKIT:
        raise ValueError(f"No voice-cost fetch for telephony provider {provider!r}")

    cost_rub = exolve_call_cost_rub(called_number, duration_seconds)
    if cost_rub <= 0:
        return None, EXOLVE_COST_SOURCE, {}
    usd_to_rub = await get_usd_to_rub()
    detail = {"called_number": called_number, "duration_s": duration_seconds, "cost_rub": cost_rub}
    return cost_rub / usd_to_rub, EXOLVE_COST_SOURCE, detail


class TransferLeg(NamedTuple):
    to: str
    seconds: int
    at_ms: int | None = None

    def to_summary(self) -> dict:
        return {"to": self.to, "seconds": self.seconds, "at_ms": self.at_ms}

    @staticmethod
    def from_summary(raw: object) -> "TransferLeg | None":
        if not isinstance(raw, dict):
            return None
        to, seconds = raw.get("to"), raw.get("seconds")
        if not isinstance(to, str) or not to:
            return None
        if not isinstance(seconds, int) or seconds <= 0:  # a zero-length leg costs nothing to price
            return None
        at_ms = raw.get("at_ms")
        return TransferLeg(to=to, seconds=seconds, at_ms=at_ms if isinstance(at_ms, int) else None)


class TelephonyCostReconciler:
    BATCH_SIZE = 100  # one DB batch per run; also stays under provider API rate limits when a fetch is needed
    LOOKBACK_HOURS = 24  # reconcile only recently-ended calls; cost lands within minutes, 24h covers retries

    async def reconcile(self) -> dict[str, int]:
        stats = {"voice_recorded": 0, "voice_skipped": 0, "transfer_recorded": 0, "transfer_skipped": 0}

        await self._reconcile_voice(stats)

        if stats["voice_recorded"] or stats["transfer_recorded"]:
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
                        Call.cost_details,
                    )
                )
                .where(
                    Call.status == CallStatusEnum.COMPLETED,
                    Call.call_sid.is_not(None),
                    Call.ended_at >= cutoff,
                    ~select(CostEvent.id)
                    .where(
                        CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE,
                        CostEvent.call_id == Call.id,
                    )
                    .exists(),
                )
                .order_by(Call.ended_at, Call.id)
                .limit(self.BATCH_SIZE)
            )
            result = await db.execute(query)
            calls = list(result.scalars().all())
            routes = await _resolve_providers(db, [c.phone_number_id for c in calls])
            call_data = [
                (
                    call.id,
                    call.workspace_id,
                    call.call_sid,
                    call.called_number,
                    call.duration,
                    routes[call.phone_number_id],
                    TransferLeg.from_summary(call.cost_details.get("transfer_leg") if call.cost_details else None),
                )
                for call in calls
            ]

        for call_id, workspace_id, call_sid, called_number, duration, route, transfer_leg in call_data:
            try:
                await self._record_transfer_leg(workspace_id, call_id, route, transfer_leg, stats)
            except Exception as e:
                logger.warning(f"Failed to price the operator leg for call {call_id} (sid={call_sid}): {e}")
                stats["transfer_skipped"] += 1

            try:
                if route.source == PhoneNumberSourceEnum.BYOC_SIP:
                    # The customer's own trunk carried the call — we owe Exolve nothing.
                    await CostService.record_reconciled_zero(
                        workspace_id=workspace_id,
                        call_id=call_id,
                        category=CostCategoryEnum.TELEPHONY_VOICE,
                        source="customer_sip_trunk",
                        detail={"call_sid": call_sid, "reason": "customer_carrier"},
                    )
                    stats["voice_skipped"] += 1
                    continue

                amount_usd, source, detail = await _voice_cost(route.provider, called_number, duration)

                if amount_usd is None:
                    await CostService.record_reconciled_zero(
                        workspace_id=workspace_id,
                        call_id=call_id,
                        category=CostCategoryEnum.TELEPHONY_VOICE,
                        source=source,
                        detail={
                            "call_sid": call_sid,
                            "called_number": called_number,
                            "duration_s": duration,
                            "reason": "provider_zero_price",
                        },
                    )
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

    async def _record_transfer_leg(
        self,
        workspace_id,
        call_id,
        route,
        transfer_leg: TransferLeg | None,
        stats: dict[str, int],
    ) -> None:
        if transfer_leg is None:
            return
        amount_usd, source, detail = await _voice_cost(route.provider, transfer_leg.to, transfer_leg.seconds)
        if amount_usd is None:
            stats["transfer_skipped"] += 1
            return
        if await CostService.record_external_usd(
            workspace_id=workspace_id,
            call_id=call_id,
            category=CostCategoryEnum.TELEPHONY_TRANSFER,
            source=source,
            amount_usd=amount_usd,
            detail={**detail, "leg": "operator", "to": transfer_leg.to},
        ):
            stats["transfer_recorded"] += 1
