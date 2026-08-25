import logging
from dataclasses import dataclass
from datetime import datetime

import httpx2

from src.enums.telephony import CallSignatureStatusEnum, CallSignatureTypeEnum
from src.infrastructure.numbers.exolve_api import BRANDED_CALL_BASE_URL, ExolveApi
from src.utils.time_utils import from_iso

logger = logging.getLogger(__name__)

WIRE_STATUSES = {1: CallSignatureStatusEnum.PENDING, 2: CallSignatureStatusEnum.ACTIVE}
WIRE_TYPES = {1: CallSignatureTypeEnum.BASIC, 2: CallSignatureTypeEnum.EXTENDED}


@dataclass(frozen=True)
class CallSignature:
    resource_id: int
    label: str
    type: CallSignatureTypeEnum
    status: CallSignatureStatusEnum
    mass_authorized: bool
    activated_at: datetime | None


class ExolveBrandedCallApi:
    """Read-only view of the подписи assigned to our Exolve account.

    Exolve publishes no registration method — базовая подпись is derived by the operator from the
    account holder's ЕГРЮЛ record and ОКВЭД activity, and расширенная подпись is filed in Exolve's
    cabinet. So a label can only ever be OBSERVED here, never created or edited.
    """

    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._api = ExolveApi(http_client, BRANDED_CALL_BASE_URL)

    async def list_signatures(self) -> list[CallSignature]:
        data = await self._api.post_idempotent("v1/GetList", {})
        parsed = (_parse(row) for row in data.get("branded_calls") or [])
        return [signature for signature in parsed if signature is not None]


def _parse(row: object) -> CallSignature | None:
    if not isinstance(row, dict):
        logger.warning(f"Exolve branded call skipped, not an object: {row!r}")
        return None
    # The reference calls the identifier resource_id while live responses return id — accept both.
    raw_id = row.get("resource_id") if row.get("resource_id") is not None else row.get("id")
    label = (row.get("label") or "").strip()
    status = WIRE_STATUSES.get(row.get("status"))
    if raw_id is None or not label or status is None:
        logger.warning(f"Exolve branded call skipped, unusable row: {row}")
        return None
    return CallSignature(
        resource_id=int(raw_id),
        label=label,
        type=WIRE_TYPES.get(row.get("type"), CallSignatureTypeEnum.BASIC),
        status=status,
        mass_authorized=bool(row.get("mav")),
        activated_at=_activated_at(row.get("activation_date")),
    )


def _activated_at(value: object) -> datetime | None:
    if not value:
        return None
    if not isinstance(value, str):
        logger.warning(f"Exolve branded call sent a non-string activation_date: {value!r}")
        return None
    try:
        return from_iso(value)
    except ValueError:
        logger.warning(f"Exolve branded call sent an unparseable activation_date: {value!r}")
        return None
