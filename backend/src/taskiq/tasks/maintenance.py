import logging
from typing import Any

from sqlalchemy import select

from src.config import CONFIG
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_number_manager
from src.models.phone_number import PhoneNumber
from src.services.call_session import CallSessionService
from src.services.numbers import AttachedSipTrunk
from src.services.retention import RetentionService
from src.services.telephony_cost import TelephonyCostReconciler
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def cleanup_stale_call_sessions_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            session_service = CallSessionService(db)
            stale_count = await session_service.cleanup_stale_sessions()

            if stale_count > 0:
                logger.info(f"Marked {stale_count} call sessions as stale")

            return {"stale_sessions_cleaned": stale_count}

        except Exception as e:
            logger.exception("Error cleaning up stale call sessions")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def reconcile_telephony_costs_task() -> dict[str, Any]:
    try:
        reconciler = TelephonyCostReconciler()
        return await reconciler.reconcile()
    except Exception as e:
        logger.exception("Error reconciling telephony costs")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "17 6 * * *"}])  # daily at 06:17 UTC
async def healthcheck_byoc_sip_trunks_task() -> dict[str, Any]:
    stats = {"checked": 0, "ok": 0, "failed": 0, "skipped": 0}

    async with db_context() as db:
        rows = await db.execute(
            select(PhoneNumber)
            .where(
                PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                PhoneNumber.sip_provider_resource_id.is_not(None),
            )
            .order_by(PhoneNumber.created_at)
        )
        phones = list(rows.scalars().all())

        for phone in phones:
            stats["checked"] += 1
            try:
                manager = get_number_manager(phone.phone_number)
            except Exception as e:
                logger.warning(f"BYOC healthcheck: cannot resolve manager for {phone.id}: {e}")
                stats["skipped"] += 1
                continue

            try:
                result = await manager.test_byoc_sip(
                    AttachedSipTrunk(provider_resource_id=phone.sip_provider_resource_id or "")
                )
            except Exception as e:
                logger.warning(f"BYOC healthcheck: provider call failed for {phone.id}: {e}")
                stats["skipped"] += 1
                continue

            phone.last_test_at = utcnow()
            phone.last_test_result = {
                "succeeded": result.succeeded,
                "reason": result.reason,
                "latency_ms": result.latency_ms,
            }
            if result.succeeded:
                stats["ok"] += 1
            else:
                stats["failed"] += 1
                logger.warning(
                    f"BYOC healthcheck: phone {phone.id} reports failed registration: {result.reason}",
                )

        await db.commit()

    if stats["checked"]:
        logger.info(f"BYOC SIP healthcheck: {stats}")
    return stats


@broker.task(schedule=[{"cron": "30 3 * * *"}])  # daily at 03:30 UTC
async def purge_expired_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            purged = await RetentionService(db).purge_expired_calls(CONFIG.RETENTION_CALL_DAYS)
            return {"calls_purged": purged}
        except Exception as e:
            logger.exception("Error purging expired calls")
            return {"status": "error", "message": str(e)}
