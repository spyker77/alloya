import logging
from dataclasses import dataclass, field
from uuid import UUID

from fastapi import Depends
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.config import CONFIG
from src.enums.telephony import CallDirectionEnum
from src.infrastructure.db import get_db
from src.infrastructure.storage import delete_file
from src.infrastructure.yandex import get_yandex_vector_store_client
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.user import ProcessingInfo
from src.services.campaign import CampaignService, contact_digest
from src.utils.phone import normalize_to_e164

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
        # Outbound: subject is called_number. Inbound: subject is outgoing_number. Normalize the query
        # side so a caller stored under one format variant still matches (rows are normalized on write).
        phone = normalize_to_e164(phone)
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
                    "speaker": message.speaker.value,
                    "kind": message.kind.value,
                    "content": message.content,
                    "sequence": message.sequence,
                    "created_at": message.created_at.isoformat() if message.created_at else None,
                }
                for message in call.messages
            ]

            export.calls.append(
                ExportCallRecord(
                    call_id=str(call.id),
                    direction=call.direction.value,
                    called_number=call.called_number,
                    outgoing_number=call.outgoing_number,
                    status=call.status.value,
                    started_at=call.started_at.isoformat() if call.started_at else None,
                    ended_at=call.ended_at.isoformat() if call.ended_at else None,
                    duration=call.duration,
                    summary=call.summary,
                    sentiment=call.sentiment.value if call.sentiment else None,
                    outcome=call.outcome.value if call.outcome else None,
                    messages=messages,
                )
            )

        return export

    async def erase_by_phone(self, phone: str, workspace_id: UUID) -> ErasureResult:
        result = ErasureResult(phone_number=phone)

        calls = await self.find_calls_by_phone(phone, workspace_id)
        call_ids = [call.id for call in calls]

        if not call_ids:
            result.campaigns_scrubbed = await self._scrub_campaigns(phone, workspace_id)
            await self.db.commit()
            return result

        recording_keys = [call.recording_key for call in calls if call.recording_key]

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

        phone = normalize_to_e164(phone)
        scrubbed_count = 0
        for campaign in campaigns:
            if not campaign.call_list:
                continue

            original_len = len(campaign.call_list)
            filtered = [
                contact for contact in campaign.call_list if normalize_to_e164(contact.get("phone") or "") != phone
            ]

            if len(filtered) < original_len:
                campaign.call_list = filtered
                await self._recover_attestation(campaign)
                scrubbed_count += 1

        return scrubbed_count

    async def _recover_attestation(self, campaign: Campaign) -> None:
        attestation = await CampaignService(self.db).current_attestation(campaign.id)
        if attestation is None:
            return
        attestation.contact_digest = contact_digest(campaign.call_list)
        attestation.contact_count = len(campaign.call_list or [])


async def get_compliance_service(db: AsyncSession = Depends(get_db)) -> ComplianceService:
    return ComplianceService(db)


@dataclass
class WorkspaceErasureCounts:
    recordings_deleted: int = 0
    documents_deleted: int = 0
    avatars_deleted: int = 0
    vectors_dropped: bool = False


@dataclass(frozen=True)
class WorkspaceStorageKeys:
    recording_keys: list[str]
    document_keys: list[str]
    avatar_keys: list[str]


async def collect_workspace_vector_store_ids(db: AsyncSession, workspace_id: UUID) -> list[str]:
    result = await db.execute(
        select(Assistant.vector_store_id).where(
            Assistant.workspace_id == workspace_id,
            Assistant.vector_store_id.isnot(None),
        )
    )
    return [vsid for vsid in result.scalars().all() if vsid]


async def collect_workspace_file_ids(db: AsyncSession, workspace_id: UUID) -> list[str]:
    # Purge file_ids so they don't orphan after every assistant VS is deleted.
    result = await db.execute(
        select(KnowledgeDocument.vector_store_file_id).where(
            KnowledgeDocument.workspace_id == workspace_id,
            KnowledgeDocument.vector_store_file_id.isnot(None),
        )
    )
    return [fid for fid in result.scalars().all() if fid]


async def collect_workspace_storage_keys(db: AsyncSession, workspace_id: UUID) -> WorkspaceStorageKeys:
    recordings = (
        (
            await db.execute(
                select(Call.recording_key).where(Call.workspace_id == workspace_id, Call.recording_key.isnot(None))
            )
        )
        .scalars()
        .all()
    )
    documents = (
        (
            await db.execute(
                select(KnowledgeDocument.storage_key).where(
                    KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.storage_key.isnot(None)
                )
            )
        )
        .scalars()
        .all()
    )
    avatars = (
        (
            await db.execute(
                select(Assistant.avatar_url).where(
                    Assistant.workspace_id == workspace_id, Assistant.avatar_url.isnot(None)
                )
            )
        )
        .scalars()
        .all()
    )
    return WorkspaceStorageKeys(
        recording_keys=list(recordings),
        document_keys=list(documents),
        avatar_keys=[a for a in avatars if a and a.startswith("avatars/")],
    )


async def purge_workspace_external_data(
    workspace_id: UUID,
    keys: WorkspaceStorageKeys,
    vector_store_ids: list[str] | None = None,
    yandex_file_ids: list[str] | None = None,
) -> WorkspaceErasureCounts:
    counts = WorkspaceErasureCounts()

    # 152-FZ: best-effort purge of VSs + files; DB delete already committed.
    if vector_store_ids:
        client = get_yandex_vector_store_client()
        for vsid in vector_store_ids:
            try:
                await client.vector_stores.delete(vsid)
                counts.vectors_dropped = True
            except Exception as e:
                logger.warning(f"Failed to delete Yandex Vector Store {vsid} for workspace {workspace_id}: {e}")
    if yandex_file_ids:
        client = get_yandex_vector_store_client()
        for fid in yandex_file_ids:
            try:
                await client.files.delete(fid)
            except Exception as e:
                logger.warning(f"Failed to delete Yandex file {fid} for workspace {workspace_id}: {e}")

    for label, key_list in (
        ("recording", keys.recording_keys),
        ("document", keys.document_keys),
        ("avatar", keys.avatar_keys),
    ):
        for key in key_list:
            try:
                await delete_file(key)
                if label == "recording":
                    counts.recordings_deleted += 1
                elif label == "document":
                    counts.documents_deleted += 1
                else:
                    counts.avatars_deleted += 1
            except Exception as e:
                logger.warning(f"Failed to delete {label} {key}: {e}")

    logger.info(
        f"Workspace external data purge for {workspace_id}: vectors_dropped={counts.vectors_dropped}, "
        f"{counts.recordings_deleted} recordings, {counts.documents_deleted} documents, {counts.avatars_deleted} avatars"
    )
    return counts


def build_account_processing_info() -> ProcessingInfo:
    return ProcessingInfo(
        operator=CONFIG.PUBLIC_LEGAL_ENTITY_NAME,
        purposes=[
            "Предоставление доступа к Сервису и управление учётной записью",
            "Аутентификация и обеспечение безопасности доступа",
            "Уведомления о работе Сервиса по выбранным каналам",
        ],
        legal_basis="Согласие субъекта и исполнение договора (ст. 6 ч. 1 п. 1 и п. 5 152-ФЗ)",
        retention="В течение срока существования учётной записи; при удалении аккаунта данные удаляются безвозвратно",
        recipients=[
            "Поставщики инфраструктуры и связи на территории РФ (актуальный перечень — в Политике конфиденциальности)",
        ],
        cross_border="Персональные данные учётной записи обрабатываются на территории Российской Федерации",
        policy_url="/privacy",
    )
