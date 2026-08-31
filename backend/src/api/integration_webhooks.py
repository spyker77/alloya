import hmac
import logging

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.dependencies import Db
from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.models.integration import IntegrationConnection
from src.services.integration_state import set_connection_status
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook/integrations", tags=["integration-webhook"])


def _verify_partner_token(provided: str | None) -> None:
    expected = (CONFIG.YCLIENTS_PARTNER_TOKEN or "").strip()
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid_partner_token")


async def _connections_for_salon(db: AsyncSession, salon_id: int) -> list[IntegrationConnection]:
    result = await db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.provider == IntegrationProviderEnum.YCLIENTS,
            IntegrationConnection.external_account_id == str(salon_id),
        )
    )
    return list(result.scalars().all())


@router.post("/yclients", status_code=status.HTTP_200_OK, response_class=Response)
async def yclients_webhook(request: Request, db: Db) -> None:
    """Приём уведомлений от YCLIENTS: при удалении приложения отключает интеграцию, при заморозке требует повторной авторизации."""
    payload = await request.json()
    _verify_partner_token(str(payload.get("partner_token") or ""))

    salon_id = payload.get("salon_id")
    event = (payload.get("event") or "").strip()
    if salon_id is None or not event:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="missing_salon_or_event")

    try:
        salon_int = int(salon_id)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="bad_salon_id") from e

    connections = await _connections_for_salon(db, salon_int)
    if not connections:
        logger.info(f"yclients_webhook orphan event={event} salon={salon_int}")
        return

    if event == "uninstall":
        for c in connections:
            await db.delete(c)
        await db.commit()
        logger.info(f"yclients_webhook uninstall salon={salon_int} removed={len(connections)}")
    elif event == "freeze":
        for c in connections:
            set_connection_status(c, IntegrationStatusEnum.NEEDS_REAUTH, "провайдер отозвал доступ")
            c.last_error = "frozen by YCLIENTS"
            c.last_health_check_at = utcnow()
        await db.commit()
        logger.info(f"yclients_webhook freeze salon={salon_int} frozen={len(connections)}")
    else:
        logger.warning(f"yclients_webhook unknown_event={event} salon={salon_int}")
