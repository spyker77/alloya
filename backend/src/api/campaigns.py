import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status

from src.dependencies import (
    AssistantSvc,
    CallSvc,
    CampaignSvc,
    CurrentUser,
    JwtUser,
    VerifiedMember,
    WorkspaceAdmin,
    WorkspaceMember,
)
from src.enums.campaign import SELF_SERVE_CALL_PURPOSES, CallPurposeEnum, CampaignStatusEnum
from src.schemas.call import CallListResponse
from src.schemas.campaign import (
    CampaignAttestationResponse,
    CampaignContact,
    CampaignCreate,
    CampaignListResponse,
    CampaignResponse,
    CampaignStatsResponse,
    CampaignUpdate,
)
from src.security.destination_filter import allowed_country_codes_phrase, looks_like_bad_destination
from src.taskiq.tasks.campaign import process_campaign_calls_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/campaigns", tags=["campaigns"])


# Toll-fraud guard: a campaign multiplies one bad destination by the whole contact list.
def _reject_blocked_destinations(call_list: list[CampaignContact]) -> None:
    blocked = [c.phone for c in call_list if looks_like_bad_destination(c.phone)]
    if not blocked:
        return
    logger.warning(f"campaign_destinations_blocked count={len(blocked)}")
    shown = ", ".join(blocked[:3]) + ("…" if len(blocked) > 3 else "")
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            f"Номера недоступны для обзвона: {shown}. "
            f"Разрешены номера с {allowed_country_codes_phrase()}; премиум-номера исключены."
        ),
    )


@router.get("")
async def list_campaigns(
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = None,
    status: CampaignStatusEnum | None = None,
) -> CampaignListResponse:
    """Возвращает постраничный список кампаний с опциональным поиском по имени и фильтром по статусу."""
    items, total = await campaign_service.list_campaigns(ws.workspace_id, page, page_size, search, status)
    return CampaignListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_campaign(
    data: CampaignCreate,
    user: CurrentUser,
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
    assistant_service: AssistantSvc,
) -> CampaignResponse:
    """
    Создаёт кампанию исходящего обзвона как черновик: ассистент, список
    контактов и расписание. Запуск — отдельным действием.
    """
    _reject_blocked_destinations(data.call_list)
    if not await assistant_service.exists_in_workspace(data.assistant_id, ws.workspace_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await campaign_service.create_campaign(data, ws.workspace_id, created_by_id=user.id)


@router.get("/{campaign_id}")
async def get_campaign(campaign_id: UUID, ws: WorkspaceMember, campaign_service: CampaignSvc) -> CampaignResponse:
    """Возвращает полную конфигурацию кампании и её агрегированные счётчики (всего / выполнено / осталось)."""
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return campaign


@router.patch("/{campaign_id}")
async def update_campaign(
    campaign_id: UUID,
    data: CampaignUpdate,
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
) -> CampaignResponse:
    """Частично обновляет кампанию. Разрешено только до запуска или на паузе — активную и завершённую менять нельзя."""
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status not in [CampaignStatusEnum.DRAFT, CampaignStatusEnum.PAUSED, CampaignStatusEnum.SCHEDULED]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Нельзя изменить кампанию в статусе {campaign.status}",
        )

    if data.call_list is not None:
        _reject_blocked_destinations(data.call_list)

    if (
        data.name
        and data.name != campaign.name
        and await campaign_service.check_name_exists(data.name, ws.workspace_id, exclude_campaign_id=campaign_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Кампания с именем «{data.name}» уже существует",
        )

    updated = await campaign_service.update_campaign(campaign_id, data, ws.workspace_id)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return updated


@router.delete("/{campaign_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_campaign(campaign_id: UUID, ws: WorkspaceAdmin, campaign_service: CampaignSvc) -> None:
    """
    Удаляет кампанию. Допустимо только если кампания не запущена. Звонки из
    кампании сохраняются как исторические записи.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status not in [
        CampaignStatusEnum.DRAFT,
        CampaignStatusEnum.COMPLETED,
        CampaignStatusEnum.STOPPED,
    ]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Нельзя удалить кампанию в статусе {campaign.status}",
        )

    deleted = await campaign_service.delete_campaign(campaign_id, ws.workspace_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")


async def require_attestation(campaign, campaign_service) -> None:
    """Единственная точка, где обзвон допускается к запуску.

    Заказчик — оператор персональных данных своей базы, мы — обработчик по поручению. Без
    действующего подтверждения кампания не стартует: ни через start, ни через rerun.
    """
    if not await campaign_service.attestation_covers(campaign):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Подтвердите, что обзвон идёт по вашей базе клиентов и согласие на обработку получено",
        )


@router.post("/{campaign_id}/attest", status_code=status.HTTP_201_CREATED)
async def attest_campaign(
    campaign_id: UUID,
    call_purpose: CallPurposeEnum,
    request: Request,
    user: JwtUser,
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
) -> CampaignAttestationResponse:
    """
    Фиксирует подтверждение заказчика: обзвон идёт по его базе клиентов и согласие на обработку
    получено. Без действующего подтверждения кампания не запускается. Запись хранит, кто и когда
    подтвердил, с какого адреса и на какой объём базы — это журнал, которого ждёт ФАС от того,
    кто ссылается на согласие.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if call_purpose not in SELF_SERVE_CALL_PURPOSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Рекламный обзвон недоступен: нужно предварительное явное согласие абонента на рекламу",
        )

    attestation = await campaign_service.record_attestation(
        campaign=campaign,
        user_id=user.id,
        call_purpose=call_purpose,
        client_ip=request.client.host if request.client else None,
    )
    return CampaignAttestationResponse.model_validate(attestation)


@router.post("/{campaign_id}/start")
async def start_campaign(campaign_id: UUID, ws: VerifiedMember, campaign_service: CampaignSvc) -> CampaignResponse:
    """
    Запускает кампанию: планировщик начинает ставить звонки в очередь по её
    расписанию и лимитам. Работает для черновиков и приостановленных кампаний;
    требует непустого списка контактов.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status not in [CampaignStatusEnum.DRAFT, CampaignStatusEnum.PAUSED]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Нельзя запустить кампанию в статусе {campaign.status}",
        )

    if not campaign.call_list or len(campaign.call_list) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="В кампании нет контактов для обзвона")

    await require_attestation(campaign, campaign_service)

    started = await campaign_service.start_campaign(campaign_id, ws.workspace_id)
    if not started:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    await process_campaign_calls_task.kiq(str(campaign.id))
    return started


@router.post("/{campaign_id}/pause")
async def pause_campaign(campaign_id: UUID, ws: WorkspaceMember, campaign_service: CampaignSvc) -> CampaignResponse:
    """
    Приостанавливает активную кампанию. Уже идущие звонки продолжаются,
    новые не ставятся в очередь. Для возобновления снова запустите кампанию.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status not in (CampaignStatusEnum.RUNNING, CampaignStatusEnum.SCHEDULED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Можно приостанавливать только запущенные или запланированные кампании",
        )

    paused = await campaign_service.pause_campaign(campaign_id, ws.workspace_id)
    if not paused:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return paused


@router.post("/{campaign_id}/stop")
async def stop_campaign(campaign_id: UUID, ws: WorkspaceMember, campaign_service: CampaignSvc) -> CampaignResponse:
    """
    Полностью останавливает кампанию без возможности возобновить. Ещё не
    позвонённые контакты отменяются. Для временной остановки — пауза.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status in [CampaignStatusEnum.COMPLETED, CampaignStatusEnum.STOPPED]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Кампания уже в статусе {campaign.status}")

    stopped = await campaign_service.stop_campaign(campaign_id, ws.workspace_id)
    if not stopped:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return stopped


@router.post("/{campaign_id}/rerun")
async def rerun_campaign(campaign_id: UUID, ws: VerifiedMember, campaign_service: CampaignSvc) -> CampaignResponse:
    """
    Перезапускает завершённую или остановленную кампанию и дозванивается до
    ещё не набранных контактов. Уже сделанные звонки сохраняются и не повторяются.
    """
    campaign = await campaign_service.get_campaign_by_id(campaign_id, ws.workspace_id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")

    if campaign.status not in [CampaignStatusEnum.COMPLETED, CampaignStatusEnum.STOPPED]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Нельзя перезапустить кампанию в статусе {campaign.status}",
        )

    await require_attestation(campaign, campaign_service)

    rerun = await campaign_service.rerun_campaign(campaign_id, ws.workspace_id)
    if not rerun:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return rerun


@router.post("/{campaign_id}/clone", status_code=status.HTTP_201_CREATED)
async def clone_campaign(
    campaign_id: UUID,
    user: CurrentUser,
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
) -> CampaignResponse:
    """Создаёт новую кампанию-черновик с настройками оригинала. Звонки исходной кампании не копируются."""
    campaign = await campaign_service.clone_campaign(campaign_id, ws.workspace_id, cloned_by_id=user.id)
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return campaign


@router.get("/{campaign_id}/stats")
async def get_campaign_stats(
    campaign_id: UUID,
    ws: WorkspaceMember,
    campaign_service: CampaignSvc,
) -> CampaignStatsResponse:
    """Возвращает агрегированную статистику кампании: счётчики по статусам, успех/неуспех, длительность и стоимость."""
    stats = await campaign_service.get_campaign_stats(campaign_id, ws.workspace_id)
    if stats is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Кампания не найдена")
    return stats


@router.get("/{campaign_id}/calls")
async def list_campaign_calls(
    campaign_id: UUID,
    ws: WorkspaceMember,
    call_service: CallSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> CallListResponse:
    """Возвращает постраничный список звонков, сгенерированных указанной кампанией."""
    items, total = await call_service.list_calls_for_campaign(ws.workspace_id, campaign_id, page, page_size)
    return CallListResponse(items=items, total=total, page=page, page_size=page_size)
