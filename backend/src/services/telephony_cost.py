import logging
from datetime import timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import (
    CALL_TERMINAL_STATUSES,
    DEFAULT_TELEPHONY_PROVIDER,
    REGION_CARRIERS,
    CallDirectionEnum,
    PhoneNumberSourceEnum,
    TelephonyCarrierEnum,
    TelephonyProviderEnum,
)
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.cost_tracking import CostService
from src.services.exolve_pricing import (
    EXOLVE_MARKING_TARIFF_URL,
    EXOLVE_OUTBOUND_EFFECTIVE_ON,
    EXOLVE_OUTBOUND_TARIFF_URL,
    EXOLVE_TARIFF_CHECKED_ON,
    EXOLVE_VOICE_TARIFF_URL,
    exolve_marking_cost_rub,
    exolve_voice_cost_rub,
)
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class PhoneRoute(NamedTuple):
    provider: TelephonyProviderEnum | None
    source: PhoneNumberSourceEnum | None


async def _resolve_providers(db: AsyncSession, phone_number_ids: list[UUID | None]) -> dict[UUID | None, PhoneRoute]:
    result = {None: PhoneRoute(None, None)}
    unique_ids = {pid for pid in phone_number_ids if pid is not None}
    if not unique_ids:
        return result
    rows = await db.execute(
        select(
            PhoneNumber.id,
            PhoneNumber.provider,
            PhoneNumber.source,
        ).where(PhoneNumber.id.in_(unique_ids))
    )
    for pid, provider, source in rows.all():
        result[pid] = PhoneRoute(provider, source)
    for pid in unique_ids - result.keys():
        result[pid] = PhoneRoute(None, None)
    return result


def platform_carrier() -> TelephonyCarrierEnum | None:
    return REGION_CARRIERS.get(CONFIG.REGION)


def _voice_cost(
    route: PhoneRoute,
    called_number: str,
    duration_seconds: int,
    direction: CallDirectionEnum,
) -> tuple[float | None, str, dict]:
    detail = {"called_number": called_number, "duration_s": duration_seconds, "direction": direction.value}
    if route.source is PhoneNumberSourceEnum.BYOC_SIP:
        return 0.0, "customer_sip_trunk", {**detail, "reason": "customer_carrier"}
    if route.provider is not TelephonyProviderEnum.LIVEKIT or platform_carrier() is None:
        return None, "unknown_carrier", {**detail, "reason": "carrier_not_configured"}
    if platform_carrier() is not TelephonyCarrierEnum.EXOLVE:
        raise ValueError(f"No voice estimator for {platform_carrier()}")
    amount = exolve_voice_cost_rub(called_number, duration_seconds, direction)
    detail.update(
        cost_rub=amount,
        tariff_url=EXOLVE_OUTBOUND_TARIFF_URL if direction is CallDirectionEnum.OUTGOING else EXOLVE_VOICE_TARIFF_URL,
        tariff_checked_on=EXOLVE_TARIFF_CHECKED_ON,
        tariff_effective_on=EXOLVE_OUTBOUND_EFFECTIVE_ON if direction is CallDirectionEnum.OUTGOING else None,
        reason="tariff_estimate" if amount is not None else "tariff_unknown",
        rounding_assumption="started_minute; outbound_sessions_under_3s_unbilled",
    )
    return amount, TelephonyCarrierEnum.EXOLVE.value, detail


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
        if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
            return None
        at_ms = raw.get("at_ms")
        return TransferLeg(to=to, seconds=seconds, at_ms=at_ms if isinstance(at_ms, int) else None)


class CostedCall(NamedTuple):
    id: UUID
    workspace_id: UUID
    call_sid: str
    number: str
    duration: int
    direction: CallDirectionEnum
    route: PhoneRoute
    transfer: TransferLeg | None


class TelephonyCostReconciler:
    BATCH_SIZE = 100
    LOOKBACK_HOURS = 24

    async def reconcile(self) -> dict[str, int]:
        stats = {
            f"{leg}_{outcome}": 0
            for leg in ("voice", "transfer", "marking")
            for outcome in ("recorded", "skipped", "unknown")
        }
        for category, leg in (
            (CostCategoryEnum.TELEPHONY_VOICE, "voice"),
            (CostCategoryEnum.TELEPHONY_TRANSFER, "transfer"),
            (CostCategoryEnum.TELEPHONY_MARKING, "marking"),
        ):
            for call in await self._pending_calls(category):
                try:
                    amount, source, detail = self._estimate(call, category)
                    recorded = await CostService.record_estimate(
                        call.workspace_id,
                        call.id,
                        category,
                        source,
                        amount,
                        CurrencyEnum.RUB,
                        {**detail, "call_sid": call.call_sid},
                    )
                    outcome = "unknown" if amount is None else "recorded" if amount > 0 else "skipped"
                    stats[f"{leg}_{outcome}"] += int(recorded)
                except Exception:
                    logger.exception(f"Failed to estimate {leg} cost for call {call.id}")
                    stats[f"{leg}_skipped"] += 1
        if any(stats.values()):
            logger.info(f"Telephony cost estimates: {stats}")
        if any(stats[f"{leg}_unknown"] for leg in ("voice", "transfer", "marking")):
            logger.warning(f"Telephony tariff coverage incomplete: {stats}")
        return stats

    async def _pending_calls(self, category: CostCategoryEnum) -> list[CostedCall]:
        ended = func.coalesce(Call.ended_at, Call.updated_at)
        query = (
            select(Call)
            .options(
                load_only(
                    Call.id,
                    Call.workspace_id,
                    Call.call_sid,
                    Call.phone_number_id,
                    Call.called_number,
                    Call.outgoing_number,
                    Call.duration,
                    Call.direction,
                    Call.cost_details,
                )
            )
            .where(
                Call.status.in_(CALL_TERMINAL_STATUSES),
                Call.call_sid.is_not(None),
                ended >= utcnow() - timedelta(hours=self.LOOKBACK_HOURS),
                ~select(CostEvent.id).where(CostEvent.category == category, CostEvent.call_id == Call.id).exists(),
            )
            .order_by(ended, Call.id)
            .limit(self.BATCH_SIZE)
        )
        if category is CostCategoryEnum.TELEPHONY_TRANSFER:
            query = query.where(Call.cost_details["transfer_leg"].astext.is_not(None))
        if category is CostCategoryEnum.TELEPHONY_MARKING:
            query = query.where(Call.direction == CallDirectionEnum.OUTGOING)
        async with db_context() as db:
            calls = list((await db.execute(query)).scalars())
            routes = await _resolve_providers(db, [call.phone_number_id for call in calls])
            return [
                CostedCall(
                    call.id,
                    call.workspace_id,
                    call.call_sid,
                    call.called_number,
                    call.duration,
                    call.direction,
                    PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)
                    if call.phone_number_id is None
                    and call.direction is CallDirectionEnum.OUTGOING
                    and CONFIG.PLATFORM_CALLER_ID
                    and call.outgoing_number == CONFIG.PLATFORM_CALLER_ID
                    else routes[call.phone_number_id],
                    TransferLeg.from_summary((call.cost_details or {}).get("transfer_leg")),
                )
                for call in calls
            ]

    @staticmethod
    def _estimate(call: CostedCall, category: CostCategoryEnum) -> tuple[float | None, str, dict]:
        if category is CostCategoryEnum.TELEPHONY_VOICE:
            return _voice_cost(call.route, call.number, call.duration, call.direction)
        if category is CostCategoryEnum.TELEPHONY_TRANSFER:
            if call.transfer is None:
                return None, "unknown_carrier", {"reason": "invalid_transfer_summary"}
            amount, source, detail = _voice_cost(
                PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None),
                call.transfer.to,
                call.transfer.seconds,
                CallDirectionEnum.OUTGOING,
            )
            return amount, source, {**detail, "leg": "operator", "to": call.transfer.to}
        if category is not CostCategoryEnum.TELEPHONY_MARKING:
            raise ValueError(f"No telephony estimator for {category}")
        if call.route.source is PhoneNumberSourceEnum.BYOC_SIP:
            return 0.0, "customer_sip_trunk", {"reason": "customer_carrier"}
        if call.route.provider is not TelephonyProviderEnum.LIVEKIT or platform_carrier() is None:
            return None, "unknown_carrier", {"reason": "carrier_not_configured"}
        if platform_carrier() is not TelephonyCarrierEnum.EXOLVE:
            raise ValueError(f"No marking estimator for {platform_carrier()}")
        return (
            exolve_marking_cost_rub(call.number),
            TelephonyCarrierEnum.EXOLVE.value,
            {
                "called_number": call.number,
                "direction": call.direction.value,
                "initiated_calls": 1,
                "tariff_url": EXOLVE_MARKING_TARIFF_URL,
                "tariff_checked_on": EXOLVE_TARIFF_CHECKED_ON,
                "assumption": "marking_applies; published_mobile_maximum_without_operator_lookup",
                "scope": "original_dial; transfer_attempts_and_other_optional_services_not_observed",
            },
        )
