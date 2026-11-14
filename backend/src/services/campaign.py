import logging
from hashlib import sha256
from uuid import UUID

from fastapi import Depends
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.campaign import (
    CallPurposeEnum,
    CampaignAttestationReasonEnum,
    CampaignStatusEnum,
    ScheduleTypeEnum,
)
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum
from src.infrastructure.db import get_db, lock_rows
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.campaign_attestation import CampaignAttestation
from src.models.workspace import Workspace
from src.schemas.campaign import CampaignCreate, CampaignStatsResponse, CampaignUpdate
from src.utils.db_utils import paginate
from src.utils.naming import generate_clone_name
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

CONSENT_ATTESTATION_VERSION = "2026-08"


class CampaignStatusPreventsDeletion(Exception):
    pass


class CampaignCallsPreventDeletion(Exception):
    pass


def contact_digest(call_list: list[dict] | None) -> str:
    numbers = sorted({normalize_to_e164(c.get("phone") or "") for c in (call_list or []) if c.get("phone")})
    return sha256("\n".join(numbers).encode()).hexdigest()


class CampaignService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_campaign_by_id(
        self,
        campaign_id: UUID,
        workspace_id: UUID,
        for_update: bool = False,
    ) -> Campaign | None:
        query = select(Campaign).where(Campaign.id == campaign_id, Campaign.workspace_id == workspace_id)
        result = await (lock_rows(self.db, query) if for_update else self.db.execute(query))
        return result.scalar_one_or_none()

    async def list_campaigns(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
        search: str | None = None,
        status: CampaignStatusEnum | None = None,
    ) -> tuple[list[Campaign], int]:
        conditions = [Campaign.workspace_id == workspace_id]
        if search:
            pattern = f"%{search}%"
            conditions.append(or_(Campaign.name.ilike(pattern), Campaign.description.ilike(pattern)))
        if status:
            conditions.append(Campaign.status == status)

        query = select(Campaign).where(*conditions).order_by(Campaign.created_at.desc())
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def create_campaign(self, data: CampaignCreate, workspace_id: UUID, created_by_id: UUID) -> Campaign:
        call_list_data = [c.model_dump() for c in data.call_list] if data.call_list else None
        campaign = Campaign(
            name=data.name,
            description=data.description,
            assistant_id=data.assistant_id,
            workspace_id=workspace_id,
            created_by_id=created_by_id,
            schedule_type=data.schedule_type,
            scheduled_at=data.scheduled_at,
            cron_expression=data.cron_expression,
            call_list=call_list_data,
            calling_hours=data.calling_hours.model_dump(mode="json") if data.calling_hours else None,
        )

        self.db.add(campaign)
        await self.db.commit()

        logger.info(f"Created campaign {campaign.id} for workspace {workspace_id}")
        return campaign

    async def update_campaign(self, campaign_id: UUID, data: CampaignUpdate, workspace_id: UUID) -> Campaign | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id, for_update=True)
        if not campaign:
            return None

        update_data = data.model_dump(exclude_unset=True)
        if update_data.get("calling_hours") is not None:
            update_data["calling_hours"] = data.calling_hours.model_dump(mode="json")
        for key, value in update_data.items():
            setattr(campaign, key, value)

        await self.db.commit()

        logger.info(f"Updated campaign {campaign_id}")
        return campaign

    async def delete_campaign(self, campaign_id: UUID, workspace_id: UUID) -> bool:
        target = (Campaign.id == campaign_id, Campaign.workspace_id == workspace_id)
        status = (await lock_rows(self.db, select(Campaign.status).where(*target))).scalar_one_or_none()
        if status is None:
            return False
        if status not in (CampaignStatusEnum.DRAFT, CampaignStatusEnum.COMPLETED, CampaignStatusEnum.STOPPED):
            raise CampaignStatusPreventsDeletion()

        processing = select(Call.id).where(Call.campaign_id == campaign_id, Call.status == CallStatusEnum.PROCESSING)
        serving = (
            select(CallSession.id)
            .join(Call, Call.id == CallSession.call_id)
            .where(Call.campaign_id == campaign_id, CallSession.status == CallSessionStatusEnum.ACTIVE)
        )
        if await self.db.scalar(select(processing.exists() | serving.exists())):
            raise CampaignCallsPreventDeletion()

        await self.db.execute(delete(Campaign).where(*target))
        await self.db.commit()

        logger.info(f"Deleted campaign {campaign_id}")
        return True

    async def current_attestation(self, campaign_id: UUID) -> CampaignAttestation | None:
        result = await self.db.execute(
            select(CampaignAttestation)
            .where(
                CampaignAttestation.campaign_id == campaign_id,
                CampaignAttestation.text_version == CONSENT_ATTESTATION_VERSION,
            )
            .order_by(CampaignAttestation.attested_at.desc(), CampaignAttestation.id.desc())
        )
        return result.scalars().first()

    async def attestation_covers(self, campaign: Campaign) -> bool:
        attestation = await self.current_attestation(campaign.id)
        if attestation is None:
            return False
        return attestation.contact_digest == contact_digest(campaign.call_list)

    async def record_attestation(
        self,
        campaign: Campaign,
        user_id: UUID,
        call_purpose: CallPurposeEnum,
        client_ip: str | None,
    ) -> CampaignAttestation:
        digest = contact_digest(campaign.call_list)
        existing = await self.current_attestation(campaign.id)
        if existing and existing.contact_digest == digest and existing.call_purpose == call_purpose:
            return existing
        attestation = CampaignAttestation(
            campaign_id=campaign.id,
            workspace_id=campaign.workspace_id,
            attested_by_id=user_id,
            text_version=CONSENT_ATTESTATION_VERSION,
            call_purpose=call_purpose,
            contact_count=len(campaign.call_list or []),
            contact_digest=digest,
            attested_ip=client_ip,
            reason=CampaignAttestationReasonEnum.USER_ATTESTED,
        )
        self.db.add(attestation)
        await self.db.commit()
        logger.info(f"Campaign {campaign.id} attested by user {user_id} (v{CONSENT_ATTESTATION_VERSION})")
        return attestation

    async def carry_attestation_through_subject_erasure(self, campaign: Campaign) -> CampaignAttestation | None:
        prior = await self.current_attestation(campaign.id)
        if prior is None:
            return None
        digest = contact_digest(campaign.call_list)
        if prior.contact_digest == digest:
            return prior
        derived = CampaignAttestation(
            campaign_id=campaign.id,
            workspace_id=campaign.workspace_id,
            attested_by_id=prior.attested_by_id,
            text_version=prior.text_version,
            call_purpose=prior.call_purpose,
            contact_count=len(campaign.call_list or []),
            contact_digest=digest,
            attested_ip=prior.attested_ip,
            reason=CampaignAttestationReasonEnum.SUBJECT_ERASURE,
            derived_from_id=prior.id,
        )
        self.db.add(derived)
        return derived

    async def start_campaign(self, campaign_id: UUID, workspace_id: UUID) -> Campaign | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id, for_update=True)
        if not campaign:
            return None

        if (
            campaign.schedule_type == ScheduleTypeEnum.SCHEDULED
            and campaign.scheduled_at
            and campaign.scheduled_at > utcnow()
        ):
            campaign.status = CampaignStatusEnum.SCHEDULED
        else:
            campaign.status = CampaignStatusEnum.RUNNING

        if not campaign.started_at:
            campaign.started_at = utcnow()

        await self.db.commit()

        logger.info(f"Started campaign {campaign_id} (status={campaign.status})")
        return campaign

    async def pause_campaign(self, campaign_id: UUID, workspace_id: UUID) -> Campaign | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id, for_update=True)
        if not campaign:
            return None

        campaign.status = CampaignStatusEnum.PAUSED
        campaign.paused_at = utcnow()
        campaign.paused_reason = None
        await self.db.commit()

        logger.info(f"Paused campaign {campaign_id}")
        return campaign

    async def stop_campaign(self, campaign_id: UUID, workspace_id: UUID) -> Campaign | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id, for_update=True)
        if not campaign:
            return None

        campaign.status = CampaignStatusEnum.STOPPED
        campaign.completed_at = utcnow()

        await self.db.execute(
            update(Call)
            .where(
                Call.campaign_id == campaign_id,
                or_(
                    Call.status.in_((CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED)),
                    (Call.status == CallStatusEnum.PROCESSING)
                    & Call.dial_claimed_at.is_(None)
                    & Call.started_at.is_(None)
                    & Call.call_sid.is_(None),
                ),
            )
            .values(status=CallStatusEnum.CANCELLED)
        )

        await self.db.commit()

        logger.info(f"Stopped campaign {campaign_id}")
        return campaign

    async def rerun_campaign(self, campaign_id: UUID, workspace_id: UUID) -> Campaign | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id, for_update=True)
        if not campaign:
            return None

        campaign.status = CampaignStatusEnum.DRAFT
        campaign.started_at = None
        campaign.completed_at = None
        await self.db.commit()

        logger.info(f"Reset campaign {campaign_id} for rerun")
        return campaign

    async def get_campaign_stats(self, campaign_id: UUID, workspace_id: UUID) -> CampaignStatsResponse | None:
        campaign = await self.get_campaign_by_id(campaign_id, workspace_id)
        if not campaign:
            return None

        result = await self.db.execute(
            select(
                func.count(Call.id).label("total_calls"),
                func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed_calls"),
                func.sum(case((Call.status == CallStatusEnum.ERROR, 1), else_=0)).label("failed_calls"),
                func.sum(case((Call.status == CallStatusEnum.QUEUED, 1), else_=0)).label("pending_calls"),
                func.sum(Call.duration).label("total_duration"),
                func.sum(Call.billed_cost).label("total_cost"),
            ).where(Call.campaign_id == campaign_id)
        )
        stats = result.one()

        total_calls = stats.total_calls or 0
        completed_calls = stats.completed_calls or 0
        failed_calls = stats.failed_calls or 0
        pending_calls = stats.pending_calls or 0
        total_duration = stats.total_duration or 0
        total_cost = int(stats.total_cost or 0)

        avg_duration = total_duration / total_calls if total_calls > 0 else 0
        total_contacts = len(campaign.call_list) if campaign.call_list else 0

        currency = (await self.db.get_one(Workspace, workspace_id)).billing_currency

        return CampaignStatsResponse(
            total_contacts=total_contacts,
            completed_calls=completed_calls,
            failed_calls=failed_calls,
            pending_calls=pending_calls,
            average_duration=round(avg_duration, 2),
            total_cost=total_cost,
            currency=currency,
        )

    async def check_name_exists(self, name: str, workspace_id: UUID, exclude_campaign_id: UUID | None = None) -> bool:
        conditions = [Campaign.name == name, Campaign.workspace_id == workspace_id]
        if exclude_campaign_id:
            conditions.append(Campaign.id != exclude_campaign_id)
        result = await self.db.execute(select(Campaign).where(*conditions))
        return result.scalar_one_or_none() is not None

    async def clone_campaign(self, campaign_id: UUID, workspace_id: UUID, cloned_by_id: UUID) -> Campaign | None:
        source = await self.get_campaign_by_id(campaign_id, workspace_id)
        if not source:
            return None

        clone_name = await generate_clone_name(
            source.name, lambda name: self.check_name_exists(name, workspace_id), max_length=255
        )

        clone = Campaign(
            workspace_id=workspace_id,
            name=clone_name,
            description=source.description,
            assistant_id=source.assistant_id,
            schedule_type=source.schedule_type,
            cron_expression=source.cron_expression,
            call_list=source.call_list,
            calling_hours=source.calling_hours,
            created_by_id=cloned_by_id,
            status=CampaignStatusEnum.DRAFT,
        )

        self.db.add(clone)
        await self.db.commit()

        logger.info(f"Cloned campaign {campaign_id} -> {clone.id} for workspace {workspace_id}")
        return clone

    async def check_and_complete_campaign(self, campaign_id: UUID) -> bool:
        result = await lock_rows(self.db, select(Campaign).where(Campaign.id == campaign_id))
        campaign = result.scalar_one_or_none()

        if not campaign or campaign.status != CampaignStatusEnum.RUNNING:
            return False

        if campaign.schedule_type == ScheduleTypeEnum.RECURRING:
            return False

        pending_result = await self.db.execute(
            select(func.count())
            .select_from(Call)
            .where(
                Call.campaign_id == campaign_id,
                Call.status.in_([CallStatusEnum.QUEUED, CallStatusEnum.PROCESSING]),
            )
        )
        pending_count = pending_result.scalar() or 0

        if pending_count > 0:
            return False

        campaign.status = CampaignStatusEnum.COMPLETED
        campaign.completed_at = utcnow()

        await self.db.commit()
        logger.info(f"Campaign {campaign_id} completed - all calls processed")

        return True


async def get_campaign_service(db: AsyncSession = Depends(get_db)) -> CampaignService:
    return CampaignService(db)
