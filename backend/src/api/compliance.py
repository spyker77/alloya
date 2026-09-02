import logging

from fastapi import APIRouter, HTTPException, Query, Request, status

from src.dependencies import ComplianceSvc, JwtUser, WorkspaceAdmin, WorkspaceSvc
from src.enums.compliance import ComplianceAuditActionEnum
from src.schemas.compliance import ErasureRequest, ErasureResponse, ExportCallResponse, ExportResponse
from src.services.compliance import ActiveCallsPreventDeletion, ExportResult, ExternalDataDeletionError
from src.taskiq.tasks.email import send_erasure_confirmation_email_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/compliance", tags=["compliance"])


@router.post("/erase")
async def erase_data_by_phone(
    payload: ErasureRequest,
    request: Request,
    user: JwtUser,
    ws: WorkspaceAdmin,
    compliance_service: ComplianceSvc,
    workspace_service: WorkspaceSvc,
) -> ErasureResponse:
    """
    152-ФЗ ст. 21 (право на удаление). Безвозвратно удаляет все данные,
    связанные с указанным номером в рамках рабочего пространства. Действие
    необратимо; администратор получает письменное подтверждение.
    """
    try:
        result = await compliance_service.erase_by_phone(payload.phone_number, ws.workspace_id)
    except ActiveCallsPreventDeletion as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Дождитесь завершения активного звонка и повторите удаление",
        ) from exc
    except ExternalDataDeletionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Не удалось полностью удалить данные. Повторите попытку",
        ) from exc
    await compliance_service.record_audit_event(
        action=ComplianceAuditActionEnum.ERASE,
        phone=result.phone_number,
        workspace_id=ws.workspace_id,
        requested_by_id=user.id,
        result_count=result.calls_deleted,
        request_ip=request.client.host if request.client else None,
        details={
            "recordings_deleted": result.recordings_deleted,
            "campaigns_scrubbed": result.campaigns_scrubbed,
        },
    )

    workspace = await workspace_service.get_workspace_by_id(ws.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    await send_erasure_confirmation_email_task.kiq(
        to_email=user.email,
        workspace_name=workspace.name,
        phone_number=result.phone_number,
        requested_by=user.email,
        calls_deleted=result.calls_deleted,
        recordings_deleted=result.recordings_deleted,
        campaigns_scrubbed=result.campaigns_scrubbed,
    )

    return ErasureResponse(
        phone_number=result.phone_number,
        calls_deleted=result.calls_deleted,
        recordings_deleted=result.recordings_deleted,
        campaigns_scrubbed=result.campaigns_scrubbed,
    )


@router.get("/export")
async def export_data_by_phone(
    request: Request,
    user: JwtUser,
    ws: WorkspaceAdmin,
    compliance_service: ComplianceSvc,
    phone_number: str = Query(..., min_length=10, max_length=20, description="Phone number to export data for"),
) -> ExportResponse:
    """
    152-ФЗ ст. 14 (право на доступ). Возвращает все данные, связанные с
    указанным номером в рамках рабочего пространства: метаданные звонков
    и расшифровки.
    """
    result: ExportResult = await compliance_service.export_by_phone(phone_number, ws.workspace_id)
    await compliance_service.record_audit_event(
        action=ComplianceAuditActionEnum.EXPORT,
        phone=result.phone_number,
        workspace_id=ws.workspace_id,
        requested_by_id=user.id,
        result_count=result.total_calls,
        request_ip=request.client.host if request.client else None,
        details=None,
    )
    return ExportResponse(
        phone_number=result.phone_number,
        total_calls=result.total_calls,
        calls=[
            ExportCallResponse(
                call_id=call.call_id,
                direction=call.direction,
                called_number=call.called_number,
                outgoing_number=call.outgoing_number,
                status=call.status,
                started_at=call.started_at,
                ended_at=call.ended_at,
                duration=call.duration,
                summary=call.summary,
                sentiment=call.sentiment,
                outcome=call.outcome,
                messages=call.messages,
            )
            for call in result.calls
        ],
    )
