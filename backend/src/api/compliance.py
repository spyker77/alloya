import logging

from fastapi import APIRouter, HTTPException, Query, status

from src.dependencies import ComplianceSvc, WorkspaceAdmin, WorkspaceSvc
from src.schemas.compliance import ErasureRequest, ErasureResponse, ExportCallResponse, ExportResponse
from src.services.compliance import ExportResult
from src.taskiq.tasks.email import send_erasure_confirmation_email_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/compliance", tags=["compliance"])


@router.post("/erase")
async def erase_data_by_phone(
    request: ErasureRequest,
    user: WorkspaceAdmin,
    compliance_service: ComplianceSvc,
    workspace_service: WorkspaceSvc,
) -> ErasureResponse:
    """
    152-ФЗ ст. 21 (право на удаление). Безвозвратно удаляет все данные,
    связанные с указанным номером в рамках рабочего пространства. Действие
    необратимо; администратор получает письменное подтверждение.
    """
    result = await compliance_service.erase_by_phone(request.phone_number, user.workspace_id)

    # Confirmation is a legal obligation — enqueue via taskiq so SMTP hiccups
    # retry instead of surfacing as a 5xx after the data is already gone.
    workspace = await workspace_service.get_workspace_by_id(user.workspace_id)
    if workspace is None:
        # Shouldn't happen: the user authenticated as a member of this workspace.
        # If we somehow reach this with a deleted workspace, fail loud rather than
        # crash on AttributeError mid-email-enqueue.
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
    user: WorkspaceAdmin,
    compliance_service: ComplianceSvc,
    phone_number: str = Query(..., min_length=10, max_length=20, description="Phone number to export data for"),
) -> ExportResponse:
    """
    152-ФЗ ст. 14 (право на доступ). Возвращает все данные, связанные с
    указанным номером в рамках рабочего пространства: метаданные звонков,
    транскрипции, подписанные ссылки на записи.
    """
    result: ExportResult = await compliance_service.export_by_phone(phone_number, user.workspace_id)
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
