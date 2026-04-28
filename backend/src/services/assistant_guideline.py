import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.assistant import AssistantGuidelineStatusEnum
from src.models.assistant_guideline import AssistantGuideline

logger = logging.getLogger(__name__)


def _normalize(text: str) -> str:
    return text.strip().rstrip(".").lower()


class AssistantGuidelineService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_active(self, assistant_id: UUID, workspace_id: UUID) -> list[AssistantGuideline]:
        result = await self.db.execute(
            select(AssistantGuideline)
            .where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.workspace_id == workspace_id,
                AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
            )
            .order_by(AssistantGuideline.created_at)
        )
        return list(result.scalars().all())

    async def count_active(self, assistant_id: UUID, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count(AssistantGuideline.id)).where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.workspace_id == workspace_id,
                AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
            )
        )
        return int(result.scalar_one() or 0)

    async def create_guideline(
        self,
        *,
        workspace_id: UUID,
        assistant_id: UUID,
        source_call_id: UUID | None,
        guideline: str,
        reason: str,
        transcript_excerpt: str,
    ) -> AssistantGuideline:
        record = AssistantGuideline(
            workspace_id=workspace_id,
            assistant_id=assistant_id,
            source_call_id=source_call_id,
            guideline=guideline,
            reason=reason,
            transcript_excerpt=transcript_excerpt,
            status=AssistantGuidelineStatusEnum.ACTIVE,
        )
        self.db.add(record)
        await self.db.flush()
        return record

    async def exists_normalized(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
        guideline_text: str,
    ) -> bool:
        target = _normalize(guideline_text)
        if not target:
            return False
        result = await self.db.execute(
            select(AssistantGuideline.guideline).where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.workspace_id == workspace_id,
                AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
            )
        )
        return any(_normalize(existing) == target for (existing,) in result.all())
