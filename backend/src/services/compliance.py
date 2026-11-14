import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from src.config import CONFIG
from src.enums.compliance import ComplianceAuditActionEnum, ExternalObjectKindEnum
from src.enums.telephony import (
    BILLABLE_RENTED_SOURCES,
    CALL_TERMINAL_STATUSES,
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import LiveKitSipTrunkManager
from src.infrastructure.db import get_db, lock_and_refresh, lock_rows
from src.infrastructure.storage import RECORDING_PREFIX, delete_file, recording_storage_key
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.compliance_audit_event import ComplianceAuditEvent
from src.models.do_not_call import DoNotCallNumber
from src.models.knowledge_document import KnowledgeDocument
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.user import ProcessingInfo
from src.services.assistant_learning import erase_call_guidelines
from src.services.campaign import CampaignService
from src.services.email import send_stuck_external_deletions_email
from src.services.knowledge_backends import get_knowledge_backend
from src.services.numbers import SipRouteChangedError
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class ActiveCallsPreventDeletion(RuntimeError):
    pass


class RentalInFlightPreventsDeletion(RuntimeError):
    pass


EXTERNAL_DELETION_RETRY_DELAYS = (
    timedelta(minutes=15),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=2),
    timedelta(hours=4),
    timedelta(hours=8),
    timedelta(hours=16),
    timedelta(hours=24),
)
EXTERNAL_DELETION_ALERT_AFTER_ATTEMPTS = 6
CALL_ERASURE_BATCH_SIZE = 500


@dataclass
class ErasureResult:
    phone_number: str
    calls_deleted: int = 0
    recordings_deleted: int = 0
    recordings_deferred: int = 0
    campaigns_scrubbed: int = 0
    do_not_call_retained: int = 0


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
        phone = normalize_to_e164(phone)
        return or_(
            and_(Call.direction == CallDirectionEnum.OUTGOING, Call.called_number == phone),
            and_(Call.direction == CallDirectionEnum.INCOMING, Call.outgoing_number == phone),
        )

    def _calls_by_phone_query(self, phone: str, workspace_id: UUID):
        return (
            select(Call)
            .options(selectinload(Call.messages))
            .where(Call.workspace_id == workspace_id, self._phone_number_filter(phone))
            .order_by(Call.created_at.desc())
        )

    async def find_calls_by_phone(self, phone: str, workspace_id: UUID) -> list[Call]:
        result = await self.db.execute(self._calls_by_phone_query(phone, workspace_id))
        return list(result.scalars().all())

    async def lock_calls_by_phone(self, phone: str, workspace_id: UUID) -> list[Call]:
        await self.db.flush()
        result = await lock_and_refresh(
            self.db,
            select(Call)
            .options(load_only(Call.id, Call.workspace_id, Call.status, Call.recording_key))
            .where(Call.workspace_id == workspace_id, self._phone_number_filter(phone))
            .order_by(Call.id),
            Call,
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
                    "interrupted": message.interrupted,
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

    async def record_audit_event(
        self,
        action: ComplianceAuditActionEnum,
        phone: str,
        workspace_id: UUID,
        requested_by_id: UUID,
        result_count: int,
        request_ip: str | None,
        details: dict | None,
    ) -> ComplianceAuditEvent:
        normalized = normalize_to_e164(phone)
        audit_key = hashlib.sha256(f"alloya:compliance-audit:{CONFIG.SECRET_KEY}".encode()).digest()
        digest = hmac.new(audit_key, f"{workspace_id}:{normalized}".encode(), hashlib.sha256).hexdigest()
        event = ComplianceAuditEvent(
            action=action,
            workspace_id=workspace_id,
            requested_by_id=requested_by_id,
            subject_digest=digest,
            subject_last4=normalized[-4:],
            result_count=result_count,
            request_ip=request_ip,
            details=details,
        )
        self.db.add(event)
        await self.db.commit()
        return event

    async def erase_by_phone(self, phone: str, workspace_id: UUID) -> ErasureResult:
        result = ErasureResult(phone_number=phone)

        await lock_rows(self.db, select(Workspace).where(Workspace.id == workspace_id), Workspace)
        calls = await self.lock_calls_by_phone(phone, workspace_id)
        call_ids = [call.id for call in calls]
        matches = (Call.workspace_id == workspace_id, self._phone_number_filter(phone))
        if any(call.status == CallStatusEnum.PROCESSING for call in calls) or (
            calls
            and await self.db.scalar(
                select(
                    exists().where(
                        CallSession.call_id.in_(select(Call.id).where(*matches)),
                        CallSession.workspace_id == workspace_id,
                        CallSession.status == CallSessionStatusEnum.ACTIVE,
                    )
                )
            )
        ):
            await self.db.rollback()
            raise ActiveCallsPreventDeletion()

        if not calls:
            result.campaigns_scrubbed = await self._scrub_campaigns(phone, workspace_id)
            result.do_not_call_retained = await self._count_do_not_call(phone, workspace_id)
            await self.db.commit()
            return result

        recording_keys = [call.recording_key for call in calls if call.recording_key]

        for key in recording_keys:
            await defer_external_deletion(
                self.db,
                ExternalObjectKindEnum.STORAGE_OBJECT,
                key,
                workspace_id,
                RuntimeError("Recording erasure pending storage deletion"),
            )

        for offset in range(0, len(call_ids), CALL_ERASURE_BATCH_SIZE):
            captured = (
                Call.workspace_id == workspace_id,
                Call.id.in_(call_ids[offset : offset + CALL_ERASURE_BATCH_SIZE]),
            )
            await erase_call_guidelines(self.db, select(Call.id, Call.workspace_id).where(*captured))
            removed = await self.db.execute(
                delete(Call).where(*captured), execution_options={"synchronize_session": False}
            )
            result.calls_deleted += removed.rowcount

        result.campaigns_scrubbed = await self._scrub_campaigns(phone, workspace_id)
        result.do_not_call_retained = await self._count_do_not_call(phone, workspace_id)

        await self.db.commit()

        for key in recording_keys:
            try:
                await delete_file(key)
            except Exception as exc:
                result.recordings_deferred += 1
                logger.exception(f"Recording {key} could not be deleted now; deferred to the retry queue")
                settlement = (
                    update(PendingExternalDeletion)
                    .where(
                        PendingExternalDeletion.kind == ExternalObjectKindEnum.STORAGE_OBJECT,
                        PendingExternalDeletion.reference == key,
                    )
                    .values(last_error=str(exc)[:500])
                )
            else:
                result.recordings_deleted += 1
                settlement = delete(PendingExternalDeletion).where(
                    PendingExternalDeletion.kind == ExternalObjectKindEnum.STORAGE_OBJECT,
                    PendingExternalDeletion.reference == key,
                )
            try:
                await self.db.execute(settlement, execution_options={"synchronize_session": False})
                await self.db.commit()
            except Exception:
                await self.db.rollback()
                logger.exception(f"Recording cleanup handle for workspace {workspace_id} could not be settled")

        masked_phone = phone[:4] + "***" + phone[-4:] if len(phone) > 8 else "***"
        logger.info(
            f"Data erasure (152-FZ) for {masked_phone} in workspace {workspace_id}: "
            f"{result.calls_deleted} calls, {result.recordings_deleted} recordings, "
            f"{result.campaigns_scrubbed} campaigns scrubbed"
        )

        return result

    async def _count_do_not_call(self, phone: str, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(DoNotCallNumber)
            .where(
                DoNotCallNumber.workspace_id == workspace_id,
                DoNotCallNumber.phone == normalize_to_e164(phone),
            )
        )
        return result.scalar_one()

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
                await CampaignService(self.db).carry_attestation_through_subject_erasure(campaign)
                scrubbed_count += 1

        return scrubbed_count


async def get_compliance_service(db: AsyncSession = Depends(get_db)) -> ComplianceService:
    return ComplianceService(db)


@dataclass
class WorkspaceErasureCounts:
    recordings_deleted: int = 0
    documents_deleted: int = 0
    avatars_deleted: int = 0
    vectors_dropped: bool = False
    deferred: int = 0


@dataclass(frozen=True)
class WorkspaceStorageKeys:
    recording_keys: list[str]
    document_keys: list[str]
    avatar_keys: list[str]


async def lock_workspaces_for_deletion(db: AsyncSession, workspace_ids: list[UUID]) -> list[Workspace]:
    ordered_ids = sorted(set(workspace_ids), key=str)
    if not ordered_ids:
        return []

    workspace_result = await lock_rows(
        db,
        select(Workspace).where(Workspace.id.in_(ordered_ids)).order_by(Workspace.id),
        Workspace,
    )
    workspaces = list(workspace_result.scalars().all())
    serving = exists().where(
        CallSession.call_id == Call.id,
        CallSession.workspace_id == Call.workspace_id,
        CallSession.status == CallSessionStatusEnum.ACTIVE,
    )
    call_result = await lock_rows(
        db,
        select(Call.id, Call.status, serving.label("serving"))
        .where(
            Call.workspace_id.in_(ordered_ids),
            or_(Call.status.not_in(CALL_TERMINAL_STATUSES), serving),
        )
        .order_by(Call.id),
        Call,
    )
    if any(call.status == CallStatusEnum.PROCESSING or call.serving for call in call_result):
        raise ActiveCallsPreventDeletion()
    connecting = (
        await db.execute(
            select(
                exists().where(
                    PhoneNumber.workspace_id.in_(ordered_ids),
                    or_(
                        PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                        PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                    ),
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                )
            )
        )
    ).scalar_one()
    if connecting:
        raise RentalInFlightPreventsDeletion()
    return workspaces


async def collect_workspace_vector_store_ids(db: AsyncSession, workspace_id: UUID) -> list[str]:
    result = await db.execute(
        select(Assistant.vector_store_id).where(
            Assistant.workspace_id == workspace_id,
            Assistant.vector_store_id.isnot(None),
        )
    )
    return [vsid for vsid in result.scalars().all() if vsid]


async def collect_workspace_file_ids(db: AsyncSession, workspace_id: UUID) -> list[str]:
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


def _retry_delay(attempts: int) -> timedelta:
    return EXTERNAL_DELETION_RETRY_DELAYS[min(max(attempts, 1), len(EXTERNAL_DELETION_RETRY_DELAYS)) - 1]


async def defer_external_deletion(
    db: AsyncSession,
    kind: ExternalObjectKindEnum,
    reference: str,
    workspace_id: UUID | None,
    error: Exception,
) -> None:
    await db.execute(
        pg_insert(PendingExternalDeletion)
        .values(
            kind=kind,
            reference=reference,
            workspace_id=workspace_id,
            attempts=1,
            last_error=str(error)[:500],
            next_attempt_at=utcnow() + _retry_delay(1),
        )
        .on_conflict_do_nothing(constraint="uq_pending_external_deletions_kind_reference")
    )


async def stage_sip_revocations(
    db: AsyncSession,
    workspace_id: UUID,
    phone_id: UUID,
    number: str,
    outbound: str | None,
    inbound: str | None,
    rule: str | None,
    rule_trunk: str | None,
) -> list[tuple[ExternalObjectKindEnum, str]]:
    resources = []
    if rule or inbound:
        rule_reference = "" if inbound else rule
        resources.append(
            (ExternalObjectKindEnum.SIP_DISPATCH_RULE, f"{phone_id}/{number}/{rule_trunk or ''}/{rule_reference}")
        )
    for direction, trunk in (("in", inbound), ("out", outbound)):
        if trunk:
            resources.append((ExternalObjectKindEnum.SIP_TRUNK, f"{phone_id}/{number}/{direction}/{trunk}"))
    for kind, reference in resources:
        await defer_external_deletion(db, kind, reference, workspace_id, RuntimeError("SIP revocation pending"))
    return resources


async def revoke_sip_object(manager: LiveKitSipTrunkManager, kind: ExternalObjectKindEnum, reference: str) -> bool:
    if kind == ExternalObjectKindEnum.SIP_DISPATCH_RULE:
        phone_id, number, inbound_id, rule_id = reference.split("/")
        if rule_id:
            rule = await manager.get_individual_dispatch_rule(rule_id)
        else:
            rule = await manager.find_dispatch_rule(f"byoc-dispatch-{phone_id}", inbound_id)
        if rule is None:
            return True
        if rule.name != f"byoc-dispatch-{phone_id}" or list(rule.trunk_ids) != [inbound_id]:
            raise SipRouteChangedError()
        inbound = await manager.get_inbound_trunk(inbound_id)
        if inbound and (inbound.name != f"byoc-in-{phone_id}" or list(inbound.numbers) != [number]):
            raise SipRouteChangedError()
        return await manager.delete_dispatch_rule(rule.sip_dispatch_rule_id)
    phone_id, number, direction, trunk_id = reference.split("/")
    get_trunk = {"in": manager.get_inbound_trunk, "out": manager.get_outbound_trunk}[direction]
    trunk = await get_trunk(trunk_id)
    if trunk is None:
        return True
    if trunk.name != f"byoc-{direction}-{phone_id}" or list(trunk.numbers) != [number]:
        raise SipRouteChangedError()
    return await manager.delete_trunk(trunk_id)


async def delete_external_object(kind: ExternalObjectKindEnum, reference: str) -> None:
    match kind:
        case ExternalObjectKindEnum.STORAGE_OBJECT:
            await delete_file(reference)
        case ExternalObjectKindEnum.VECTOR_STORE:
            await get_knowledge_backend().delete_store(reference)
        case ExternalObjectKindEnum.YANDEX_FILE:
            await get_knowledge_backend().delete_file(reference)
        case ExternalObjectKindEnum.SIP_TRUNK | ExternalObjectKindEnum.SIP_DISPATCH_RULE:
            if not await revoke_sip_object(LiveKitSipTrunkManager(), kind, reference):
                raise RuntimeError("SIP revocation pending")
        case ExternalObjectKindEnum.SIP_OUTBOUND_ROUTE:
            phone_id, number = reference.split("/", 1)
            manager = LiveKitSipTrunkManager()
            trunk = await manager.find_outbound_trunk(UUID(phone_id), number)
            if trunk and not await manager.delete_trunk(trunk.sip_trunk_id):
                raise RuntimeError("SIP trunk revocation pending")
        case _:
            raise ValueError(f"Unsupported external object kind: {kind}")


async def recording_deletion_is_blocked(db: AsyncSession, reference: str, workspace_id: UUID | None) -> bool:
    if workspace_id is not None:
        await lock_rows(db, select(Workspace).where(Workspace.id == workspace_id), Workspace)
    ownership = Call.recording_key == reference
    if reference.startswith(RECORDING_PREFIX) and reference.endswith(".mp3"):
        try:
            call_id = UUID(reference[len(RECORDING_PREFIX) : -4])
        except ValueError:
            pass
        else:
            if recording_storage_key(call_id) == reference:
                media_open = exists().where(
                    CallSession.call_id == Call.id,
                    CallSession.workspace_id == Call.workspace_id,
                    CallSession.ended_at.is_(None),
                    CallSession.status.in_((CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE)),
                )
                ownership = or_(ownership, and_(Call.id == call_id, Call.recording_key.is_(None), media_open))
    query = select(Call.id).where(ownership).limit(1)
    if workspace_id is not None:
        query = query.where(Call.workspace_id == workspace_id)
    return (await db.execute(query)).scalar_one_or_none() is not None


async def purge_workspace_external_data(
    db: AsyncSession,
    workspace_id: UUID,
    keys: WorkspaceStorageKeys,
    vector_store_ids: list[str] | None = None,
    yandex_file_ids: list[str] | None = None,
) -> WorkspaceErasureCounts:
    counts = WorkspaceErasureCounts()

    async def attempt(kind: ExternalObjectKindEnum, reference: str) -> bool:
        try:
            await delete_external_object(kind, reference)
            return True
        except Exception as exc:
            logger.exception(f"{kind.value} {reference} of workspace {workspace_id} could not be deleted now; deferred")
            await defer_external_deletion(db, kind, reference, workspace_id, exc)
            counts.deferred += 1
            return False

    routes = await lock_rows(
        db,
        select(
            PhoneNumber.id,
            PhoneNumber.phone_number,
            PhoneNumber.status,
            PhoneNumber.sip_uri,
            PhoneNumber.sip_dispatch_rule_id,
            PhoneNumber.sip_inbound_trunk_id,
            PhoneNumber.sip_provider_resource_id,
        )
        .where(PhoneNumber.workspace_id == workspace_id, PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP)
        .order_by(PhoneNumber.id),
        PhoneNumber,
    )
    for phone_id, number, status, sip_uri, rule, inbound, outbound in routes:
        if status == PhoneNumberStatusEnum.PROVISIONING:
            raise RentalInFlightPreventsDeletion()
        if sip_uri and not outbound:
            await defer_external_deletion(
                db,
                ExternalObjectKindEnum.SIP_OUTBOUND_ROUTE,
                f"{phone_id}/{number}",
                workspace_id,
                RuntimeError("SIP trunk revocation pending"),
            )
        await stage_sip_revocations(db, workspace_id, phone_id, number, outbound, inbound, rule, inbound)
    for vsid in vector_store_ids or []:
        if await attempt(ExternalObjectKindEnum.VECTOR_STORE, vsid):
            counts.vectors_dropped = True
    for fid in yandex_file_ids or []:
        await attempt(ExternalObjectKindEnum.YANDEX_FILE, fid)
    for key in keys.recording_keys:
        counts.recordings_deleted += await attempt(ExternalObjectKindEnum.STORAGE_OBJECT, key)
    for key in keys.document_keys:
        counts.documents_deleted += await attempt(ExternalObjectKindEnum.STORAGE_OBJECT, key)
    for key in keys.avatar_keys:
        counts.avatars_deleted += await attempt(ExternalObjectKindEnum.STORAGE_OBJECT, key)

    logger.info(
        f"Workspace external data purge for {workspace_id}: vectors_dropped={counts.vectors_dropped}, "
        f"{counts.recordings_deleted} recordings, {counts.documents_deleted} documents, {counts.avatars_deleted} avatars, "
        f"{counts.deferred} deferred"
    )
    return counts


async def retry_pending_external_deletions(db: AsyncSession) -> dict[str, int]:
    now = utcnow()
    due = list(
        (
            await db.execute(
                select(PendingExternalDeletion)
                .where(PendingExternalDeletion.next_attempt_at <= now)
                .order_by(PendingExternalDeletion.next_attempt_at)
                .limit(200)
            )
        ).scalars()
    )
    finished = failed = 0
    stuck: list[PendingExternalDeletion] = []
    for row in due:
        if row.kind is ExternalObjectKindEnum.STORAGE_OBJECT:
            blocked = await recording_deletion_is_blocked(db, row.reference, row.workspace_id)
            if blocked:
                await db.execute(
                    update(PendingExternalDeletion)
                    .where(PendingExternalDeletion.id == row.id)
                    .values(next_attempt_at=utcnow() + _retry_delay(row.attempts)),
                    execution_options={"synchronize_session": False},
                )
                await db.commit()
                continue
        await db.commit()
        try:
            await delete_external_object(row.kind, row.reference)
        except Exception as exc:
            row.attempts += 1
            row.last_error = str(exc)[:500]
            row.next_attempt_at = utcnow() + _retry_delay(row.attempts)
            failed += 1
            if row.attempts >= EXTERNAL_DELETION_ALERT_AFTER_ATTEMPTS and row.alerted_at is None:
                stuck.append(row)
            continue
        await db.delete(row)
        finished += 1
    if stuck and await send_stuck_external_deletions_email(CONFIG.EMAIL_OPS, stuck):
        for row in stuck:
            row.alerted_at = utcnow()
    await db.commit()
    return {"due": len(due), "finished": finished, "failed": failed, "alerted": len(stuck)}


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
