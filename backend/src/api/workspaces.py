import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.config import CONFIG
from src.dependencies import CurrentUser, PaymentSvc, WorkspaceAdmin, WorkspaceOwner, WorkspaceSvc, WorkspaceUser
from src.enums.common import CountryCodeEnum, WorkspaceRoleEnum
from src.infrastructure.dadata import lookup_by_inn
from src.infrastructure.payments.base import wire_provider_configured
from src.schemas.workspace import (
    AcceptInviteRequest,
    InviteCreateRequest,
    InviteResponse,
    LegalEntityLookupRequest,
    LegalEntityLookupResponse,
    LegalEntityProfileResponse,
    LegalEntityProfileUpsertRequest,
    RequestInvoiceRequest,
    SbpPaymentRequest,
    SbpPaymentResponse,
    TransferOwnershipRequest,
    UpdateMemberRoleRequest,
    WorkspaceMemberResponse,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from src.taskiq.tasks.email import send_invitation_email_task, send_invoice_request_notification_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("")
async def get_current_workspace(user: WorkspaceUser, workspace_service: WorkspaceSvc) -> WorkspaceResponse:
    """Возвращает данные рабочего пространства текущего пользователя."""
    workspace = await workspace_service.get_workspace_by_id(user.workspace_id)
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    return workspace


@router.patch("")
async def update_workspace(
    data: WorkspaceUpdateRequest,
    user: WorkspaceAdmin,
    workspace_service: WorkspaceSvc,
) -> WorkspaceResponse:
    """Обновляет имя рабочего пространства."""
    workspace = await workspace_service.update_workspace(user.workspace_id, data.name)
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    return workspace


@router.get("/members")
async def list_workspace_members(user: WorkspaceUser, workspace_service: WorkspaceSvc) -> list[WorkspaceMemberResponse]:
    """Возвращает список участников рабочего пространства с их ролями."""
    return await workspace_service.list_workspace_users(user.workspace_id)


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(user_id: UUID, user: WorkspaceOwner, workspace_service: WorkspaceSvc):
    """
    Удаляет участника из рабочего пространства. Нельзя удалить самого себя и
    нельзя удалить единственного владельца.
    """
    if user_id == user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя удалить самого себя")

    # Check if target user is the last owner.
    target_result = await workspace_service.list_workspace_users(user.workspace_id)
    target_user = next((u for u in target_result if u.id == user_id), None)
    if target_user and target_user.workspace_role == WorkspaceRoleEnum.OWNER:
        owner_count = await workspace_service.count_owners(user.workspace_id)
        if owner_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя удалить единственного владельца"
            )

    success = await workspace_service.remove_user_from_workspace(user.workspace_id, user_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")


@router.patch("/members/{user_id}/role")
async def update_member_role(
    user_id: UUID,
    data: UpdateMemberRoleRequest,
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
) -> WorkspaceMemberResponse:
    """Меняет роль участника. Изменение собственной роли запрещено — для смены владельца используйте отдельный эндпоинт transfer."""
    if user_id == user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя изменить собственную роль")

    updated_user = await workspace_service.update_user_role(user.workspace_id, user_id, data.role)
    if not updated_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    return updated_user


@router.post("/invites", status_code=status.HTTP_201_CREATED)
async def create_invite(
    data: InviteCreateRequest,
    user: WorkspaceAdmin,
    workspace_service: WorkspaceSvc,
) -> InviteResponse:
    """
    Создаёт код приглашения в рабочее пространство с указанной ролью и лимитами
    (срок и число использований). Если передан `email`, получателю уходит
    письмо со ссылкой.
    """
    invite = await workspace_service.create_invite(
        workspace_id=user.workspace_id,
        created_by_id=user.id,
        role=data.role,
        expires_in_days=data.expires_in_days,
        max_uses=data.max_uses,
    )

    if data.email:
        workspace = await workspace_service.get_workspace_by_id(user.workspace_id)
        if workspace is None:
            # Race: workspace deleted between auth and this call. Fail loud.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
        await send_invitation_email_task.kiq(
            to_email=data.email,
            workspace_name=workspace.name,
            inviter_name=user.email,
            role=data.role.value,
            invite_code=invite.code,
            # ``expires_at`` is nullable — invites with ``None`` never expire.
            expires_at_iso=invite.expires_at.isoformat() if invite.expires_at else None,
            max_uses=invite.max_uses,
        )
        logger.info(f"Invitation email queued for workspace {user.workspace_id}")

    return invite


@router.get("/invites")
async def list_invites(user: WorkspaceAdmin, workspace_service: WorkspaceSvc) -> list[InviteResponse]:
    """Возвращает все активные приглашения рабочего пространства."""
    return await workspace_service.list_invites(user.workspace_id)


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_invite(invite_id: UUID, user: WorkspaceAdmin, workspace_service: WorkspaceSvc):
    """Аннулирует приглашение — код больше не принимается к использованию."""
    success = await workspace_service.delete_invite(user.workspace_id, invite_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Приглашение не найдено")


@router.post("/join")
async def join_workspace(
    data: AcceptInviteRequest,
    user: CurrentUser,
    workspace_service: WorkspaceSvc,
) -> WorkspaceResponse:
    """
    Присоединяет текущего пользователя к рабочему пространству по коду
    приглашения. Пользователь должен не состоять ни в одном рабочем пространстве;
    код должен быть действительным и не израсходованным.
    """
    if user.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Вы уже состоите в рабочем пространстве. Сначала покиньте текущее.",
        )

    workspace = await workspace_service.accept_invite(data.code, user)
    if not workspace:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недействительный, просроченный или израсходованный код приглашения",
        )

    return workspace


@router.post("/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_workspace(user: WorkspaceUser, workspace_service: WorkspaceSvc):
    """
    Выход текущего пользователя из рабочего пространства. Единственный владелец
    не может выйти — сначала передайте права другому участнику.
    """
    if user.workspace_role == WorkspaceRoleEnum.OWNER:
        owner_count = await workspace_service.count_owners(user.workspace_id)
        if owner_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя покинуть как единственный владелец. Передайте права владения или удалите рабочее пространство.",
            )

    await workspace_service.remove_user_from_workspace(user.workspace_id, user.id)


@router.get("/legal-entity-profile")
async def get_legal_entity_profile(
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
) -> LegalEntityProfileResponse | None:
    """Возвращает реквизиты юр. лица рабочего пространства (для безналичной оплаты). `null`, если не заполнены."""
    profile = await workspace_service.get_legal_entity_profile(user.workspace_id)
    if profile is None:
        return None
    return await payment_service.build_legal_entity_profile_response(profile)


@router.patch("/legal-entity-profile")
async def upsert_legal_entity_profile(
    data: LegalEntityProfileUpsertRequest,
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
) -> LegalEntityProfileResponse:
    """Создаёт или обновляет реквизиты юр. лица (форма, налоговый ID, адрес, контакты) для безналичной оплаты."""
    try:
        profile = await workspace_service.upsert_legal_entity_profile(
            workspace_id=user.workspace_id,
            data=data.model_dump(),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return await payment_service.build_legal_entity_profile_response(profile)


@router.post("/request-invoice")
async def request_invoice(
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
    data: RequestInvoiceRequest | None = None,
) -> LegalEntityProfileResponse:
    """Выставляет счёт по безналу. Автоматически через T-API при наличии `plan_id` и настроенных учётных данных, иначе вручную (меняет статус, уведомляет менеджера)."""
    body = data or RequestInvoiceRequest()
    if wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER) and (plan_id := body.plan_id) is not None:
        try:
            await payment_service.create_invoice_for_subscription(
                workspace_id=user.workspace_id,
                plan_id=plan_id,
                billing_interval=body.billing_interval,
                is_renewal=False,
                subscription_id=None,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

        profile = await workspace_service.get_legal_entity_profile(user.workspace_id)
        if profile is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Профиль юр. лица не найден")
        logger.info(
            f"Wire invoice auto-issued via {CONFIG.PRIMARY_WIRE_PROVIDER.value} for workspace {user.workspace_id}"
        )
        return await payment_service.build_legal_entity_profile_response(profile)

    profile = await workspace_service.mark_invoice_requested(user.workspace_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Перед запросом счёта заполните реквизиты юридического лица.",
        )

    workspace = await workspace_service.get_workspace_by_id(user.workspace_id)
    await send_invoice_request_notification_task.kiq(
        workspace_id=str(user.workspace_id),
        workspace_name=workspace.name if workspace else "(unknown)",
        entity_name=profile.entity_name,
        tax_id=profile.tax_id,
        contact_email=profile.contact_email,
        requester_email=user.email,
    )
    logger.info(f"Invoice request queued (manual fallback) for workspace {user.workspace_id}")

    return await payment_service.build_legal_entity_profile_response(profile)


@router.post("/request-sbp-payment")
async def request_sbp_payment(
    data: SbpPaymentRequest,
    user: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> SbpPaymentResponse:
    """Возвращает СБП B2B deeplink/QR для мгновенной оплаты подписки. 503 если учётные данные банка не настроены."""
    if not wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Оплата через СБП временно недоступна. Используйте онлайн-оплату или классический безналичный расчёт.",
        )

    try:
        payment, deeplink = await payment_service.create_sbp_payment_for_subscription(
            workspace_id=user.workspace_id,
            plan_id=data.plan_id,
            billing_interval=data.billing_interval,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    if payment.provider_transaction_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SBP payment created without provider transaction id",
        )

    return SbpPaymentResponse(
        payment_id=payment.id,
        qr_id=payment.provider_transaction_id,
        deeplink=deeplink,
        amount=payment.amount,
    )


@router.post("/legal-entity-lookup")
async def legal_entity_lookup(
    data: LegalEntityLookupRequest,
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
) -> LegalEntityLookupResponse:
    """Поиск юр. лица по ИНН через DaData для автозаполнения формы. Только для RU; BY/KZ возвращают `{"found": false}`."""
    workspace = await workspace_service.get_workspace_by_id(user.workspace_id)
    if workspace is None or workspace.country_code != CountryCodeEnum.RU:
        return LegalEntityLookupResponse(found=False)
    return await lookup_by_inn(data.inn) or LegalEntityLookupResponse(found=False)


@router.post("/transfer")
async def transfer_ownership(
    data: TransferOwnershipRequest,
    user: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
) -> WorkspaceMemberResponse:
    """
    Передаёт права владения рабочим пространством другому участнику. Текущий
    владелец становится администратором; новый владелец возвращается в ответе.
    """
    if data.user_id == user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя передать права владения самому себе"
        )

    new_owner = await workspace_service.transfer_ownership(user.workspace_id, user.id, data.user_id)
    if not new_owner:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден в этом рабочем пространстве"
        )

    return new_owner
