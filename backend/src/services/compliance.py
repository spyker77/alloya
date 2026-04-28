import logging
from dataclasses import dataclass, field
from uuid import UUID

from fastapi import Depends
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.telephony import CallDirectionEnum
from src.infrastructure.db import get_db
from src.infrastructure.storage import delete_file
from src.models.call import Call
from src.models.campaign import Campaign

logger = logging.getLogger(__name__)


@dataclass
class ErasureResult:
    phone_number: str
    calls_deleted: int = 0
    recordings_deleted: int = 0
    campaigns_scrubbed: int = 0


@dataclass(frozen=True)
class ExportCallRecord:
    call_id: str
    direction: str
    called_number: str
    outgoing_number: str
    status: str
    started_at: str | None
    ended_at: str | None
    duration: int
    summary: str | None
    sentiment: str | None
    outcome: str | None
    messages: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class ExportResult:
    phone_number: str
    total_calls: int = 0
    calls: list[ExportCallRecord] = field(default_factory=list)


class ComplianceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _phone_number_filter(phone: str):
        # Outbound: subject is called_number. Inbound: subject is outgoing_number.
        return or_(
            and_(Call.direction == CallDirectionEnum.OUTGOING, Call.called_number == phone),
            and_(Call.direction == CallDirectionEnum.INCOMING, Call.outgoing_number == phone),
        )

    async def find_calls_by_phone(self, phone: str, workspace_id: UUID) -> list[Call]:
        result = await self.db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(
                Call.workspace_id == workspace_id,
                self._phone_number_filter(phone),
            )
            .order_by(Call.created_at.desc())
        )
        return list(result.scalars().all())

    async def export_by_phone(self, phone: str, workspace_id: UUID) -> ExportResult:
        calls = await self.find_calls_by_phone(phone, workspace_id)

        export = ExportResult(phone_number=phone, total_calls=len(calls))

        for call in calls:
            messages = [
                {
                    "speaker": message.speaker.value if hasattr(message.speaker, "value") else str(message.speaker),
                    "content": message.content,
                    "sequence": message.sequence,
                    "created_at": message.created_at.isoformat() if message.created_at else None,
                }
                for message in call.messages
            ]

            export.calls.append(
                ExportCallRecord(
                    call_id=str(call.id),
                    direction=call.direction.value if hasattr(call.direction, "value") else str(call.direction),
                    called_number=call.called_number,
                    outgoing_number=call.outgoing_number,
                    status=call.status.value if hasattr(call.status, "value") else str(call.status),
                    started_at=call.started_at.isoformat() if call.started_at else None,
                    ended_at=call.ended_at.isoformat() if call.ended_at else None,
                    duration=call.duration,
                    summary=call.summary,
                    sentiment=call.sentiment.value if call.sentiment and hasattr(call.sentiment, "value") else None,
                    outcome=call.outcome.value if call.outcome and hasattr(call.outcome, "value") else None,
                    messages=messages,
                )
            )

        return export

    async def erase_by_phone(self, phone: str, workspace_id: UUID) -> ErasureResult:
        result = ErasureResult(phone_number=phone)

        calls = await self.find_calls_by_phone(phone, workspace_id)
        call_ids = [call.id for call in calls]

        if not call_ids:
            # Still scrub campaigns even if there are no calls.
            result.campaigns_scrubbed = await self._scrub_campaigns(phone, workspace_id)
            return result

        recording_keys = [call.recording_key for call in calls if call.recording_key]

        # Messages cascade via "all, delete-orphan".
        await self.db.execute(delete(Call).where(Call.id.in_(call_ids)))
        result.calls_deleted = len(call_ids)

        result.campaigns_scrubbed = await self._scrub_campaigns(phone, workspace_id)

        await self.db.commit()

        # Delete recordings after DB commit — otherwise orphaned rows could point at deleted files.
        for key in recording_keys:
            try:
                await delete_file(key)
                result.recordings_deleted += 1
            except Exception as e:
                logger.warning(f"Failed to delete recording {key}: {e}")

        masked_phone = phone[:4] + "***" + phone[-4:] if len(phone) > 8 else "***"
        logger.info(
            f"Data erasure (152-FZ) for {masked_phone} in workspace {workspace_id}: "
            f"{result.calls_deleted} calls, {result.recordings_deleted} recordings, "
            f"{result.campaigns_scrubbed} campaigns scrubbed"
        )

        return result

    async def _scrub_campaigns(self, phone: str, workspace_id: UUID) -> int:
        campaigns_result = await self.db.execute(select(Campaign).where(Campaign.workspace_id == workspace_id))
        campaigns = list(campaigns_result.scalars().all())

        scrubbed_count = 0
        for campaign in campaigns:
            if not campaign.call_list:
                continue

            original_len = len(campaign.call_list)
            filtered = [contact for contact in campaign.call_list if contact.get("phone") != phone]

            if len(filtered) < original_len:
                campaign.call_list = filtered
                scrubbed_count += 1

        return scrubbed_count


async def get_compliance_service(db: AsyncSession = Depends(get_db)) -> ComplianceService:
    return ComplianceService(db)
