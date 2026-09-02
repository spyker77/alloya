import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.dependencies import InternalOnly, PartnerSvc, WorkspaceAdmin
from src.schemas.partner import MarkStatementPaidRequest, PartnerStatsResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/partner", tags=["partner"])


@router.get("/stats")
async def get_partner_stats(ws: WorkspaceAdmin, partner_service: PartnerSvc) -> PartnerStatsResponse:
    """Партнёрская статистика рабочего пространства: реферальный код, уровень, комиссия, клиенты (только owner/admin)."""
    stats = await partner_service.get_stats(ws.workspace_id)
    if stats is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    return stats


@router.post("/statements/{statement_id}/pay", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
async def pay_statement(
    statement_id: UUID,
    data: MarkStatementPaidRequest,
    _: InternalOnly,
    partner_service: PartnerSvc,
) -> None:
    # Internal (founder back-office): record a payout against a confirmed statement. Server-to-server only.
    try:
        statement = await partner_service.mark_statement_paid(statement_id, data.paid_amount, data.payout_reference)
    except ValueError as exc:
        if exc.args == ("statement_already_paid",):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="statement_already_paid") from None
        if exc.args == ("paid_amount_out_of_range",):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="paid_amount_out_of_range",
            ) from None
        raise
    if statement is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="statement_not_found")
