import csv
import io
import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.conversion import ConversionGoalEnum, ConversionStatusEnum
from src.infrastructure.metrica import upload_offline_conversions
from src.models.conversion_event import ConversionEvent
from src.models.workspace import Workspace
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

MAX_UPLOAD_ATTEMPTS = 5

CLIENT_ID_KEY = "ym_client_id"
YCLID_KEYS = ("yclid", "last_paid_yclid", "last_yclid")

CLIENT_ID_HEADER = "ClientID,Target,DateTime,Price,Currency"
YCLID_HEADER = "Yclid,Target,DateTime,Price,Currency"


async def emit_conversion(
    db: AsyncSession,
    workspace_id: UUID,
    goal: ConversionGoalEnum,
    occurred_at: datetime,
    price_minor: int | None = None,
    currency: str | None = None,
) -> None:
    result = await db.execute(
        pg_insert(ConversionEvent)
        .values(
            workspace_id=workspace_id,
            goal=goal,
            occurred_at=occurred_at,
            price_minor=price_minor,
            currency=currency,
        )
        .on_conflict_do_nothing()
    )
    if not result.rowcount:
        logger.info(f"Skipping duplicate {goal.value} conversion for workspace {workspace_id}")
        return


async def emit_attributed_conversion(
    db: AsyncSession,
    workspace_id: UUID,
    goal: ConversionGoalEnum,
    occurred_at: datetime,
    price_minor: int | None = None,
    currency: str | None = None,
) -> bool:
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None or _match_key(workspace.attribution) is None:
        return False
    if price_minor is not None and currency is None:
        currency = workspace.billing_currency.value
    await emit_conversion(db, workspace_id, goal, occurred_at, price_minor=price_minor, currency=currency)
    return True


def _match_key(attribution: dict | None) -> tuple[str, str] | None:
    if not attribution:
        return None
    if attribution.get(CLIENT_ID_KEY):
        return "client_id", str(attribution[CLIENT_ID_KEY])
    for key in YCLID_KEYS:
        if attribution.get(key):
            return "yclid", str(attribution[key])
    return None


def _row(value: str, event: ConversionEvent) -> list[str]:
    target = event.goal.value
    dt = int(event.occurred_at.timestamp())
    if event.price_minor is not None:
        price = f"{event.price_minor / 100:.2f}"
        currency = event.currency or ""
        return [value, target, str(dt), price, currency]
    return [value, target, str(dt), "", ""]


def _build_csv(header: str, rows: list[list[str]]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(header.split(","))
    writer.writerows(rows)
    return output.getvalue()


async def upload_pending_conversions(db: AsyncSession) -> dict:
    if not CONFIG.METRICA_ENABLED or not CONFIG.METRICA_OAUTH_TOKEN or not CONFIG.METRICA_COUNTER_ID:
        logger.warning("Metrica upload skipped — not enabled or missing token/counter")
        return {"status": "skipped"}

    events = list(
        (
            await db.execute(
                select(ConversionEvent).where(
                    ConversionEvent.status.in_([ConversionStatusEnum.PENDING, ConversionStatusEnum.FAILED]),
                    ConversionEvent.attempts < MAX_UPLOAD_ATTEMPTS,
                )
            )
        ).scalars()
    )
    if not events:
        return {"status": "ok", "uploaded": 0, "failed": 0, "skipped": 0}

    client_id_rows: list[list[str]] = []
    yclid_rows: list[list[str]] = []
    client_id_events: list[ConversionEvent] = []
    yclid_events: list[ConversionEvent] = []
    skipped = 0

    for event in events:
        workspace = await db.get(Workspace, event.workspace_id)
        match = _match_key(workspace.attribution if workspace else None)
        if match is None:
            event.status = ConversionStatusEnum.FAILED
            event.attempts = MAX_UPLOAD_ATTEMPTS
            skipped += 1
            logger.warning(f"Conversion {event.id} has no usable match key — marking FAILED")
            continue
        key_type, value = match
        if key_type == "client_id":
            client_id_rows.append(_row(value, event))
            client_id_events.append(event)
        else:
            yclid_rows.append(_row(value, event))
            yclid_events.append(event)

    uploaded = 0
    failed = 0
    for header, rows, batch, client_id_type in (
        (CLIENT_ID_HEADER, client_id_rows, client_id_events, "CLIENT_ID"),
        (YCLID_HEADER, yclid_rows, yclid_events, ""),
    ):
        if not batch:
            continue
        try:
            await upload_offline_conversions(
                CONFIG.METRICA_COUNTER_ID, CONFIG.METRICA_OAUTH_TOKEN, _build_csv(header, rows), client_id_type
            )
        except Exception:
            logger.exception(f"Metrica upload failed for {len(batch)} {client_id_type or 'yclid'} conversions")
            for event in batch:
                event.attempts += 1
                if event.attempts >= MAX_UPLOAD_ATTEMPTS:
                    event.status = ConversionStatusEnum.FAILED
                    failed += 1
            continue
        now = utcnow()
        for event in batch:
            event.status = ConversionStatusEnum.UPLOADED
            event.uploaded_at = now
            uploaded += 1

    await db.commit()
    return {"status": "ok", "uploaded": uploaded, "failed": failed, "skipped": skipped}
