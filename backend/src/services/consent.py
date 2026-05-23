import logging
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.infrastructure.db import get_db
from src.models.consent import Consent

logger = logging.getLogger(__name__)

CURRENT_CONSENT_VERSION = "2026-01"


class ConsentService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def record(
        self,
        consent_type: ConsentTypeEnum,
        granted: bool,
        source: ConsentSourceEnum,
        user_id: UUID | None = None,
        subject_email: str | None = None,
        policy_version: str = CURRENT_CONSENT_VERSION,
    ) -> Consent:
        if user_id is None and subject_email is None:
            raise ValueError("consent requires user_id or subject_email")
        consent = Consent(
            consent_type=consent_type,
            granted=granted,
            source=source,
            policy_version=policy_version,
            user_id=user_id,
            subject_email=subject_email,
        )
        self.db.add(consent)
        await self.db.commit()
        return consent

    async def list_current_for_user(self, user_id: UUID) -> dict[ConsentTypeEnum, bool]:
        rows = (
            (
                await self.db.execute(
                    select(Consent).where(Consent.user_id == user_id).order_by(Consent.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        return {row.consent_type: row.granted for row in rows}


async def get_consent_service(db: AsyncSession = Depends(get_db)) -> ConsentService:
    return ConsentService(db)
