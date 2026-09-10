import logging
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import Depends
from sqlalchemy import case, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.ai.agents.reflection_agent import ExcerptTurn, ReflectionResult, guideline_excerpt
from src.ai.agents.specialty_agent import derive_specialty
from src.ai.self_improve import MAX_ACTIVE_GUIDELINES, build_enhanced_prompt, normalize_guideline
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.enums.telephony import CallStatusEnum, SentimentEnum
from src.infrastructure.db import get_db, lock_and_refresh
from src.infrastructure.storage import delete_file, save_file
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.call import Call
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.assistant import (
    AssistantCreate,
    AssistantGuidelineStatusCounts,
    AssistantLeaderboardEntry,
    AssistantLeaderboardResponse,
    AssistantUpdate,
    validate_first_message,
    validate_forward_number,
    validate_recording_consent,
    validate_voice_amplua,
    validate_voice_serves_the_deployed_model,
)
from src.services.knowledge import KnowledgeAttachmentTarget, KnowledgeService
from src.taskiq.tasks.knowledge import attach_documents_to_assistant_task
from src.utils.db_utils import paginate
from src.utils.image import normalize_avatar
from src.utils.naming import generate_clone_name
from src.utils.text_utils import pluralize_ru
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

MIN_CALLS_FOR_RANKING = 3

MAX_AVATAR_SIZE = 2 * 1024 * 1024
SUPPORTED_AVATAR_MIMES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}


async def enqueue_document_attachments(assistant_id: UUID, document_ids: list[UUID]) -> None:
    if not document_ids:
        return
    try:
        await attach_documents_to_assistant_task.kiq(str(assistant_id), [str(doc_id) for doc_id in document_ids])
    except Exception:
        logger.exception(f"Failed to enqueue attach task for assistant {assistant_id}")


def _rank_leaderboard_rows(rows) -> dict:
    top_performer: AssistantLeaderboardEntry | None = None
    fastest_resolver: AssistantLeaderboardEntry | None = None
    most_cost_effective: AssistantLeaderboardEntry | None = None
    busiest: AssistantLeaderboardEntry | None = None
    needs_attention: AssistantLeaderboardEntry | None = None

    best_success_rate = -1.0
    worst_success_rate = 101.0
    shortest_duration = float("inf")
    lowest_cost = float("inf")
    most_calls = 0

    for row in rows:
        total = row.total_calls or 0
        completed = row.completed_calls or 0
        avg_dur = row.avg_duration
        avg_cost = row.avg_cost
        negative = row.negative_count or 0

        success_rate = (completed / total * 100) if total > 0 else 0
        entry_kwargs = {"assistant_id": row.assistant_id, "assistant_name": row.assistant_name}

        if total >= MIN_CALLS_FOR_RANKING and success_rate > best_success_rate:
            best_success_rate = success_rate
            top_performer = AssistantLeaderboardEntry(
                **entry_kwargs, value=success_rate, formatted_value=f"{success_rate:.0f}%"
            )

        if total >= MIN_CALLS_FOR_RANKING and success_rate < worst_success_rate:
            worst_success_rate = success_rate
            negative_ratio = (negative / total * 100) if total > 0 else 0
            if success_rate < 70 or negative_ratio > 30:
                needs_attention = AssistantLeaderboardEntry(
                    **entry_kwargs, value=success_rate, formatted_value=f"{success_rate:.0f}%"
                )

        if avg_dur is not None and avg_dur > 0 and completed >= MIN_CALLS_FOR_RANKING and avg_dur < shortest_duration:
            shortest_duration = avg_dur
            minutes, seconds = int(avg_dur // 60), int(avg_dur % 60)
            formatted = f"{minutes}м {seconds}с" if minutes > 0 else f"{seconds}с"
            fastest_resolver = AssistantLeaderboardEntry(
                **entry_kwargs, value=float(avg_dur), formatted_value=formatted
            )

        if avg_cost is not None and avg_cost > 0 and total >= MIN_CALLS_FOR_RANKING and avg_cost < lowest_cost:
            lowest_cost = avg_cost
            rubles = float(avg_cost) / 100
            most_cost_effective = AssistantLeaderboardEntry(
                **entry_kwargs, value=float(avg_cost), formatted_value=f"{rubles:.2f} ₽".replace(".", ",")
            )

        if total > most_calls:
            most_calls = total
            call_word = pluralize_ru(total, "звонок", "звонка", "звонков")
            busiest = AssistantLeaderboardEntry(
                **entry_kwargs, value=float(total), formatted_value=f"{total} {call_word}"
            )

    return {
        "top_performer": top_performer,
        "fastest_resolver": fastest_resolver,
        "most_cost_effective": most_cost_effective,
        "busiest": busiest,
        "needs_attention": needs_attention,
    }


class AssistantService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_assistant_by_id(self, assistant_id: UUID, workspace_id: UUID) -> Assistant | None:
        result = await self.db.execute(
            select(Assistant)
            .options(
                selectinload(Assistant.knowledge_documents),
            )
            .where(
                Assistant.id == assistant_id,
                Assistant.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def exists_in_workspace(self, assistant_id: UUID, workspace_id: UUID) -> bool:
        result = await self.db.execute(
            select(Assistant.id).where(
                Assistant.id == assistant_id,
                Assistant.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none() is not None

    async def _sync_knowledge_documents(
        self,
        assistant: Assistant,
        knowledge_document_ids: list[UUID],
        workspace_id: UUID,
    ) -> list[UUID]:
        prior_docs: list[KnowledgeDocument] = list(assistant.knowledge_documents)
        prior_ids = {d.id for d in prior_docs}
        if not knowledge_document_ids:
            assistant.knowledge_documents = []
            return []

        result = await self.db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id.in_(knowledge_document_ids),
                KnowledgeDocument.workspace_id == workspace_id,
            )
        )
        valid_docs = list(result.scalars().all())
        to_attach = [d for d in valid_docs if d.id not in prior_ids]
        assistant.knowledge_documents = valid_docs

        if to_attach:
            await self.db.flush()
        return [doc.id for doc in to_attach]

    async def stage_assistant(self, data: AssistantCreate, workspace_id: UUID) -> Assistant:
        knowledge_document_ids = data.knowledge_document_ids
        assistant_data = data.model_dump(exclude={"knowledge_document_ids"})
        for field_name in ("enabled_integration_connection_ids", "enabled_mcp_connection_ids"):
            if assistant_data.get(field_name) is not None:
                assistant_data[field_name] = [str(cid) for cid in assistant_data[field_name]]

        assistant = Assistant(workspace_id=workspace_id, knowledge_documents=[], **assistant_data)
        self.db.add(assistant)
        await self.db.flush()

        if knowledge_document_ids:
            await self._sync_knowledge_documents(assistant, knowledge_document_ids, workspace_id)

        return assistant

    async def create_assistant(self, data: AssistantCreate, workspace_id: UUID) -> Assistant:
        assistant = await self.stage_assistant(data, workspace_id)
        assistant.specialty = await derive_specialty(assistant.system_prompt)
        await self.db.commit()
        await enqueue_document_attachments(assistant.id, [doc.id for doc in assistant.knowledge_documents])
        return await self.get_assistant_by_id(assistant.id, workspace_id)

    async def update_assistant(self, assistant_id: UUID, data: AssistantUpdate, workspace_id: UUID) -> Assistant | None:
        assistant = await self.get_assistant_by_id(assistant_id, workspace_id)
        if not assistant:
            return None

        update_data = data.model_dump(exclude_unset=True)
        knowledge_document_ids = update_data.pop("knowledge_document_ids", None)
        knowledge_docs_was_set = "knowledge_document_ids" in data.model_dump(exclude_unset=True)

        if "voice" in update_data or "amplua" in update_data:
            effective_voice = update_data.get("voice", assistant.voice)
            effective_amplua = update_data.get("amplua", assistant.amplua)
            validate_voice_serves_the_deployed_model(effective_voice)
            validate_voice_amplua(effective_voice, effective_amplua)

        if "recording_enabled" in update_data or "recording_consent_message" in update_data:
            validate_recording_consent(
                update_data.get("recording_enabled", assistant.recording_enabled),
                update_data.get("recording_consent_message", assistant.recording_consent_message),
            )

        if "first_message_mode" in update_data or "first_message" in update_data:
            validate_first_message(
                update_data.get("first_message_mode", assistant.first_message_mode),
                update_data.get("first_message", assistant.first_message),
            )

        if "enabled_builtin_tools" in update_data or "forward_phone_number" in update_data:
            validate_forward_number(
                update_data.get("enabled_builtin_tools", assistant.enabled_builtin_tools),
                update_data.get("forward_phone_number", assistant.forward_phone_number),
            )

        if update_data.get("system_prompt") not in (None, assistant.system_prompt):
            update_data["specialty"] = await derive_specialty(update_data["system_prompt"])

        for field_name in ("enabled_integration_connection_ids", "enabled_mcp_connection_ids"):
            if update_data.get(field_name) is not None:
                update_data[field_name] = [str(cid) for cid in update_data[field_name]]

        has_changes = update_data or knowledge_docs_was_set
        if has_changes:
            document_ids_to_attach = []
            document_ids_to_remove = []
            removal_targets = []
            if knowledge_docs_was_set:
                prior_documents = [(doc.id, doc.vector_store_file_id) for doc in assistant.knowledge_documents]
                prior_store_id = assistant.vector_store_id
                document_ids_to_attach = await self._sync_knowledge_documents(
                    assistant, knowledge_document_ids or [], workspace_id
                )
                current_ids = {doc.id for doc in assistant.knowledge_documents}
                document_ids_to_remove = [doc_id for doc_id, _ in prior_documents if doc_id not in current_ids]
                removal_targets = [
                    KnowledgeAttachmentTarget(assistant_id, doc_id, workspace_id, prior_store_id, file_id)
                    for doc_id, file_id in prior_documents
                    if doc_id not in current_ids and prior_store_id and file_id
                ]
            if update_data:
                await self.db.execute(
                    update(Assistant)
                    .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
                    .values(**update_data)
                )
                assistant = await self.get_assistant_by_id(assistant_id, workspace_id)
                if not assistant:
                    return None

            if "system_prompt" in update_data:
                await self.db.refresh(assistant, ["enhanced_system_prompt"])
                await self._rebuild_learning_prompt(assistant)

            await self.db.commit()
            await enqueue_document_attachments(assistant_id, document_ids_to_attach)
            if document_ids_to_remove:
                await KnowledgeService(self.db).reconcile_removed_documents(
                    assistant_id,
                    workspace_id,
                    document_ids_to_remove,
                    removal_targets,
                )

        logger.info(f"Updated assistant {assistant_id}")
        return await self.get_assistant_by_id(assistant_id, workspace_id)

    async def delete_assistant(self, assistant_id: UUID, workspace_id: UUID) -> bool:
        assistant = await self.get_assistant_by_id(assistant_id, workspace_id)
        if not assistant:
            return False

        avatar_key = assistant.avatar_url
        vector_store_id = (
            await self.db.execute(
                delete(Assistant)
                .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
                .returning(Assistant.vector_store_id)
            )
        ).scalar_one_or_none()
        await self.db.commit()

        if avatar_key:
            try:
                await delete_file(avatar_key)
            except Exception:
                logger.exception(f"Failed to delete avatar object for assistant {assistant_id}: {avatar_key}")

        if vector_store_id:
            await KnowledgeService(self.db).delete_retired_store(vector_store_id, workspace_id)

        logger.info(f"Deleted assistant {assistant_id}")
        return True

    async def set_avatar(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
        data: bytes,
        content_type: str,
    ) -> Assistant | None:
        assistant = await self.get_assistant_by_id(assistant_id, workspace_id)
        if not assistant:
            return None

        _ = SUPPORTED_AVATAR_MIMES[content_type]
        processed = await normalize_avatar(data)
        key = f"avatars/{workspace_id}/{assistant_id}/{uuid4().hex}.webp"
        await save_file(key, processed, "image/webp")

        previous_key = assistant.avatar_url
        await self.db.execute(
            update(Assistant)
            .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
            .values(avatar_url=key)
        )
        await self.db.commit()

        if previous_key and previous_key != key:
            try:
                await delete_file(previous_key)
            except Exception:
                logger.exception(f"Failed to delete previous avatar {previous_key} for assistant {assistant_id}")

        logger.info(f"Set avatar for assistant {assistant_id}: {key}")
        return await self.get_assistant_by_id(assistant_id, workspace_id)

    async def remove_avatar(self, assistant_id: UUID, workspace_id: UUID) -> Assistant | None:
        assistant = await self.get_assistant_by_id(assistant_id, workspace_id)
        if not assistant:
            return None

        previous_key = assistant.avatar_url
        if previous_key is None:
            return assistant

        await self.db.execute(
            update(Assistant)
            .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
            .values(avatar_url=None)
        )
        await self.db.commit()

        try:
            await delete_file(previous_key)
        except Exception:
            logger.exception(f"Failed to delete avatar {previous_key} for assistant {assistant_id}")

        logger.info(f"Removed avatar for assistant {assistant_id}")
        return await self.get_assistant_by_id(assistant_id, workspace_id)

    async def list_assistants(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
        search: str | None = None,
        voice: str | None = None,
    ) -> tuple[list[Assistant], int]:
        conditions = [Assistant.workspace_id == workspace_id]
        if search:
            pattern = f"%{search}%"
            conditions.append(or_(Assistant.name.ilike(pattern), Assistant.description.ilike(pattern)))
        if voice:
            conditions.append(Assistant.voice == voice)

        query = (
            select(Assistant)
            .options(selectinload(Assistant.knowledge_documents))
            .where(*conditions)
            .order_by(Assistant.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def list_assistant_ids_for_workspace(self, workspace_id: UUID) -> list[UUID]:
        result = await self.db.execute(select(Assistant.id).where(Assistant.workspace_id == workspace_id))
        return [row[0] for row in result.all()]

    async def list_guidelines(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
        page: int,
        page_size: int,
        status: AssistantGuidelineStatusEnum | None,
    ) -> tuple[list[AssistantGuideline], int]:
        query = (
            select(AssistantGuideline)
            .where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.workspace_id == workspace_id,
            )
            .order_by(AssistantGuideline.created_at.desc(), AssistantGuideline.id.desc())
        )
        if status is not None:
            query = query.where(AssistantGuideline.status == status)
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def set_guideline_status(
        self,
        assistant_id: UUID,
        guideline_id: UUID,
        workspace_id: UUID,
        new_status: AssistantGuidelineStatusEnum,
    ) -> AssistantGuideline | None:
        assistant = (
            await lock_and_refresh(
                self.db,
                select(Assistant).where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id),
            )
        ).scalar_one_or_none()
        if assistant is None:
            return None
        guideline = (
            await self.db.execute(
                select(AssistantGuideline).where(
                    AssistantGuideline.id == guideline_id,
                    AssistantGuideline.assistant_id == assistant_id,
                    AssistantGuideline.workspace_id == workspace_id,
                )
            )
        ).scalar_one_or_none()
        if guideline is None:
            return None
        guideline.status = new_status
        await self._rebuild_learning_prompt(assistant)
        await self.db.commit()
        logger.info(f"Guideline {guideline_id} for assistant {assistant_id} set to {new_status.value}")
        return guideline

    async def apply_guidelines(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
        source_call_id: UUID,
        reflection: ReflectionResult,
        transcript: list[ExcerptTurn],
    ) -> int:
        assistant = (
            await lock_and_refresh(
                self.db,
                select(Assistant).where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id),
            )
        ).scalar_one_or_none()
        if assistant is None or not assistant.self_improve_enabled:
            return 0
        source_exists = await self.db.scalar(
            select(Call.id).where(
                Call.id == source_call_id, Call.assistant_id == assistant_id, Call.workspace_id == workspace_id
            )
        )
        if source_exists is None:
            return 0
        already_learned = await self.db.scalar(
            select(AssistantGuideline.id)
            .where(AssistantGuideline.assistant_id == assistant_id, AssistantGuideline.source_call_id == source_call_id)
            .limit(1)
        )
        if already_learned is not None:
            return 0
        active = list(
            await self.db.scalars(
                select(AssistantGuideline).where(
                    AssistantGuideline.assistant_id == assistant_id,
                    AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
                )
            )
        )
        known = {normalize_guideline(row.guideline) for row in active}
        available = max(0, MAX_ACTIVE_GUIDELINES - len(active))
        created = 0
        for candidate in reflection.guidelines:
            if created >= available:
                break
            normalized = normalize_guideline(candidate.guideline)
            if normalized in known:
                continue
            excerpt = guideline_excerpt(candidate, reflection.lapse_turn, transcript)
            self.db.add(
                AssistantGuideline(
                    workspace_id=workspace_id,
                    assistant_id=assistant_id,
                    source_call_id=source_call_id,
                    guideline=candidate.guideline,
                    reason=candidate.reason,
                    excerpt_turns=[turn.model_dump(mode="json") for turn in excerpt],
                    status=AssistantGuidelineStatusEnum.ACTIVE,
                )
            )
            known.add(normalized)
            created += 1
        if created:
            await self._rebuild_learning_prompt(assistant)
        await self.db.commit()
        return created

    async def _rebuild_learning_prompt(self, assistant: Assistant) -> None:
        await self.db.flush()
        active = await self.db.scalars(
            select(AssistantGuideline.guideline)
            .where(
                AssistantGuideline.assistant_id == assistant.id,
                AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
            )
            .order_by(AssistantGuideline.created_at, AssistantGuideline.id)
        )
        guidelines = list(active)
        assistant.enhanced_system_prompt = (
            build_enhanced_prompt(assistant.system_prompt, guidelines)
            if assistant.system_prompt and guidelines
            else None
        )

    async def count_guidelines_by_status(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
    ) -> AssistantGuidelineStatusCounts:
        result = await self.db.execute(
            select(AssistantGuideline.status, func.count())
            .where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.workspace_id == workspace_id,
            )
            .group_by(AssistantGuideline.status)
        )
        counted = dict(result.all())
        return AssistantGuidelineStatusCounts(
            active=counted.get(AssistantGuidelineStatusEnum.ACTIVE, 0),
            reverted=counted.get(AssistantGuidelineStatusEnum.REVERTED, 0),
        )

    async def check_name_exists(self, name: str, workspace_id: UUID, exclude_assistant_id: UUID | None) -> bool:
        clause = exists().where(Assistant.workspace_id == workspace_id, Assistant.name == name)
        if exclude_assistant_id:
            clause = clause.where(Assistant.id != exclude_assistant_id)
        result = await self.db.execute(select(clause))
        return bool(result.scalar())

    async def stage_clone_assistant(self, assistant_id: UUID, workspace_id: UUID) -> Assistant | None:
        source = await self.get_assistant_by_id(assistant_id, workspace_id)
        if not source:
            return None

        clone_name = await generate_clone_name(
            source.name,
            lambda name: self.check_name_exists(name, workspace_id, exclude_assistant_id=None),
            max_length=255,
        )

        clone = Assistant(
            workspace_id=workspace_id,
            name=clone_name,
            description=source.description,
            specialty=source.specialty,
            system_prompt=source.system_prompt,
            voice=source.voice,
            amplua=source.amplua,
            enabled_builtin_tools=list(source.enabled_builtin_tools),
            enabled_integration_connection_ids=(
                list(source.enabled_integration_connection_ids)
                if source.enabled_integration_connection_ids is not None
                else None
            ),
            enabled_mcp_connection_ids=(
                list(source.enabled_mcp_connection_ids) if source.enabled_mcp_connection_ids is not None else None
            ),
            first_message_mode=source.first_message_mode,
            first_message=source.first_message,
            recording_enabled=source.recording_enabled,
            recording_consent_message=source.recording_consent_message,
            role_type=source.role_type,
            transcript_email_recipients=list(source.transcript_email_recipients),
            forward_phone_number=source.forward_phone_number,
            knowledge_documents=[],
        )
        self.db.add(clone)
        await self.db.flush()

        if source.knowledge_documents:
            await self._sync_knowledge_documents(clone, [d.id for d in source.knowledge_documents], workspace_id)

        return clone

    async def clone_assistant(self, assistant_id: UUID, workspace_id: UUID) -> Assistant | None:
        clone = await self.stage_clone_assistant(assistant_id, workspace_id)
        if clone is None:
            return None
        await self.db.commit()
        await enqueue_document_attachments(clone.id, [doc.id for doc in clone.knowledge_documents])
        return await self.get_assistant_by_id(clone.id, workspace_id)

    async def get_leaderboard(self, workspace_id: UUID, days: int) -> AssistantLeaderboardResponse:
        cutoff_date = utcnow() - timedelta(days=days) if days > 0 else None

        total_assistants_result = await self.db.execute(
            select(func.count()).select_from(Assistant).where(Assistant.workspace_id == workspace_id)
        )
        total_assistants = total_assistants_result.scalar() or 0

        calls_count_query = select(func.count()).select_from(Call).where(Call.workspace_id == workspace_id)
        if cutoff_date:
            calls_count_query = calls_count_query.where(Call.created_at >= cutoff_date)
        total_calls_result = await self.db.execute(calls_count_query)
        total_calls = total_calls_result.scalar() or 0

        if total_assistants == 0 or total_calls == 0:
            return AssistantLeaderboardResponse(
                total_assistants=total_assistants,
                total_calls=total_calls,
                period_days=days,
            )

        base_conditions = [Call.workspace_id == workspace_id, Call.assistant_id.isnot(None)]
        if cutoff_date:
            base_conditions.append(Call.created_at >= cutoff_date)

        stats_query = (
            select(
                Call.assistant_id,
                Assistant.name.label("assistant_name"),
                func.count(Call.id).label("total_calls"),
                func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed_calls"),
                func.avg(case((Call.status == CallStatusEnum.COMPLETED, Call.duration), else_=None)).label(
                    "avg_duration"
                ),
                func.avg(Call.billed_cost).label("avg_cost"),
                func.sum(case((Call.sentiment == SentimentEnum.POSITIVE, 1), else_=0)).label("positive_count"),
                func.sum(case((Call.sentiment == SentimentEnum.NEGATIVE, 1), else_=0)).label("negative_count"),
            )
            .join(Assistant, Call.assistant_id == Assistant.id)
            .where(*base_conditions)
            .group_by(Call.assistant_id, Assistant.name)
            .having(func.count(Call.id) >= 1)
        )

        result = await self.db.execute(stats_query)
        rows = result.fetchall()

        if not rows:
            return AssistantLeaderboardResponse(
                total_assistants=total_assistants,
                total_calls=total_calls,
                period_days=days,
            )

        ranked = _rank_leaderboard_rows(rows)

        return AssistantLeaderboardResponse(
            **ranked,
            total_assistants=total_assistants,
            total_calls=total_calls,
            period_days=days,
        )


async def get_assistant_service(db: AsyncSession = Depends(get_db)) -> AssistantService:
    return AssistantService(db)
