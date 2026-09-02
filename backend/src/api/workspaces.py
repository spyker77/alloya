import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from src.config import CONFIG
from src.dependencies import (
    CurrentUser,
    IdentityUser,
    JwtUser,
    OnboardingUser,
    PaymentSvc,
    UserSvc,
    VerifiedOwner,
    WorkspaceAdmin,
    WorkspaceMember,
    WorkspaceOwner,
    WorkspaceSvc,
)
from src.enums.common import CountryCodeEnum
from src.infrastructure.dadata import lookup_by_inn
from src.infrastructure.payments.base import wire_provider_configured
from src.schemas.auth import LoginResponse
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
    WorkspaceCreateRequest,
    WorkspaceMemberResponse,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from src.security.session import rotate_user_session
from src.services.payment_errors import PaymentRequestError
from src.services.workspace import (
    AlreadyHasWorkspace,
    CannotModifySelf,
    LastOwnerError,
    LegalFormCountryMismatch,
    MembershipNotFound,
    RoleAssignmentForbidden,
    WorkspaceMemberView,
    WorkspaceNotFound,
)
from src.taskiq.tasks.email import send_invitation_email_task, send_invoice_request_notification_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspace", tags=["workspace"])


def _member_response(view: WorkspaceMemberView) -> WorkspaceMemberResponse:
    return WorkspaceMemberResponse(
        id=view.user.id,
        email=view.user.email,
        workspace_role=view.role,
        created_at=view.user.created_at,
    )


@router.get("")
async def get_current_workspace(ws: WorkspaceMember, workspace_service: WorkspaceSvc) -> WorkspaceResponse:
    """Возвращает данные рабочего пространства текущего пользователя."""
    workspace = await workspace_service.get_workspace_by_id(ws.workspace_id)
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    return workspace


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    data: WorkspaceCreateRequest,
    response: Response,
    user: OnboardingUser,
    workspace_service: WorkspaceSvc,
    user_service: UserSvc,
) -> LoginResponse:
    """Создаёт новое рабочее пространство, если у пользователя нет других, и переключает на него сессию."""
    try:
        workspace = await workspace_service.create_owned_workspace(user, data.name, CONFIG.REGION)
    except AlreadyHasWorkspace as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="У пользователя уже есть рабочее пространство",
        ) from exc

    refreshed_user = await user_service.get_user_by_id_with_memberships(user.id)
    if refreshed_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    access_token = rotate_user_session(response, refreshed_user, workspace.id)
    return LoginResponse(access_token=access_token, active_workspace_id=workspace.id, user=refreshed_user)


@router.patch("")
async def update_workspace(
    data: WorkspaceUpdateRequest,
    ws: WorkspaceAdmin,
    workspace_service: WorkspaceSvc,
) -> WorkspaceResponse:
    """Обновляет имя рабочего пространства."""
    workspace = await workspace_service.update_workspace(ws.workspace_id, data.name)
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено")
    return workspace


@router.get("/members")
async def list_workspace_members(ws: WorkspaceMember, workspace_service: WorkspaceSvc) -> list[WorkspaceMemberResponse]:
    """Возвращает список участников рабочего пространства с их ролями."""
    return [_member_response(v) for v in await workspace_service.list_workspace_users(ws.workspace_id)]


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(user_id: UUID, user: JwtUser, ws: WorkspaceOwner, workspace_service: WorkspaceSvc) -> None:
    """Удаляет участника из рабочего пространства. Нельзя удалить самого себя и единственного владельца."""
    try:
        await workspace_service.remove_member(ws.workspace_id, user.id, user_id)
    except CannotModifySelf as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя удалить самого себя") from e
    except LastOwnerError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя удалить единственного владельца"
        ) from e
    except MembershipNotFound as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден") from e


@router.patch("/members/{user_id}/role")
async def update_member_role(
    user_id: UUID,
    data: UpdateMemberRoleRequest,
    user: JwtUser,
    ws: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
) -> WorkspaceMemberResponse:
    """Меняет роль участника. Владелец назначается только через передачу прав; собственную роль менять нельзя."""
    try:
        member = await workspace_service.change_member_role(ws.workspace_id, user.id, ws.role, user_id, data.role)
    except CannotModifySelf as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя изменить собственную роль") from e
    except RoleAssignmentForbidden as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Назначение роли владельца возможно только через передачу прав",
        ) from e
    except LastOwnerError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя понизить единственного владельца"
        ) from e
    except MembershipNotFound as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден") from e
    return _member_response(member)


@router.post("/invites", status_code=status.HTTP_201_CREATED)
async def create_invite(
    data: InviteCreateRequest,
    user: CurrentUser,
    ws: WorkspaceAdmin,
    workspace_service: WorkspaceSvc,
) -> InviteResponse:
    """
    Создаёт код приглашения в рабочее пространство с указанной ролью и лимитами
    (срок и число использований). Если указан адрес почты, получателю уходит
    письмо со ссылкой.
    """
    if not ws.role.can_assign(data.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Нельзя пригласить с ролью выше вашей; роль владельца назначается только через передачу прав",
        )

    invite = await workspace_service.create_invite(
        workspace_id=ws.workspace_id,
        created_by_id=user.id,
        role=data.role,
        expires_in_days=data.expires_in_days,
        max_uses=data.max_uses,
    )

    if data.email:
        workspace = await workspace_service.get_workspace_by_id(ws.workspace_id)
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
        logger.info(f"Invitation email queued for workspace {ws.workspace_id}")

    return invite


@router.get("/invites")
async def list_invites(ws: WorkspaceAdmin, workspace_service: WorkspaceSvc) -> list[InviteResponse]:
    """Возвращает все активные приглашения рабочего пространства."""
    return await workspace_service.list_invites(ws.workspace_id)


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_invite(invite_id: UUID, ws: WorkspaceAdmin, workspace_service: WorkspaceSvc) -> None:
    """Аннулирует приглашение — код больше не принимается к использованию."""
    success = await workspace_service.delete_invite(ws.workspace_id, invite_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Приглашение не найдено")


@router.post("/join")
async def join_workspace(
    data: AcceptInviteRequest,
    response: Response,
    user: IdentityUser,
    workspace_service: WorkspaceSvc,
    user_service: UserSvc,
) -> LoginResponse:
    """
    Присоединяет текущего пользователя к рабочему пространству по коду
    приглашения и сразу переключает сессию на него. Повторное принятие
    уже использованного этим пользователем кода идемпотентно переключает сессию.
    """
    workspace = await workspace_service.accept_invite(data.code, user)
    if not workspace:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недействительный, просроченный или израсходованный код приглашения",
        )

    refreshed_user = await user_service.get_user_by_id_with_memberships(user.id)
    if refreshed_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    access_token = rotate_user_session(response, refreshed_user, workspace.id)
    return LoginResponse(access_token=access_token, active_workspace_id=workspace.id, user=refreshed_user)


@router.post("/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_workspace(user: JwtUser, ws: WorkspaceMember, workspace_service: WorkspaceSvc) -> None:
    """Удаляет участие текущего пользователя в рабочем пространстве, если после этого останется владелец."""
    try:
        await workspace_service.leave_workspace(ws.workspace_id, user.id)
    except LastOwnerError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя покинуть рабочее пространство, пока вы его единственный владелец. Назначьте другого "
            "владельца или удалите рабочее пространство",
        ) from e
    except MembershipNotFound as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вы не являетесь участником") from e


@router.post("/transfer")
async def transfer_ownership(
    data: TransferOwnershipRequest,
    user: JwtUser,
    ws: WorkspaceOwner,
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

    new_owner = await workspace_service.transfer_ownership(ws.workspace_id, user.id, data.user_id)
    if not new_owner:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден в этом рабочем пространстве"
        )

    return _member_response(new_owner)


@router.get("/legal-entity-profile")
async def get_legal_entity_profile(
    ws: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
) -> LegalEntityProfileResponse | None:
    """Возвращает реквизиты юр. лица рабочего пространства (для безналичной оплаты). `null`, если не заполнены."""
    profile = await workspace_service.get_legal_entity_profile(ws.workspace_id)
    if profile is None:
        return None
    return await payment_service.build_legal_entity_profile_response(profile)


@router.patch("/legal-entity-profile")
async def upsert_legal_entity_profile(
    data: LegalEntityProfileUpsertRequest,
    ws: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
) -> LegalEntityProfileResponse:
    """Создаёт или обновляет реквизиты юр. лица (форма, налоговый номер, адрес, контакты) для безналичной оплаты."""
    try:
        profile = await workspace_service.upsert_legal_entity_profile(
            workspace_id=ws.workspace_id,
            data=data.model_dump(),
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рабочее пространство не найдено") from exc
    except LegalFormCountryMismatch as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Организационно-правовая форма не соответствует стране рабочего пространства",
        ) from exc
    return await payment_service.build_legal_entity_profile_response(profile)


@router.post("/legal-entity-lookup")
async def legal_entity_lookup(
    data: LegalEntityLookupRequest,
    ws: WorkspaceOwner,
    workspace_service: WorkspaceSvc,
) -> LegalEntityLookupResponse:
    """Поиск юр. лица по ИНН через DaData для автозаполнения формы. Только для RU; BY/KZ возвращают `{"found": false}`."""
    workspace = await workspace_service.get_workspace_by_id(ws.workspace_id)
    if workspace is None or workspace.country_code != CountryCodeEnum.RU:
        return LegalEntityLookupResponse(found=False)
    return await lookup_by_inn(data.inn) or LegalEntityLookupResponse(found=False)


@router.post("/request-invoice")
async def request_invoice(
    user: JwtUser,
    ws: VerifiedOwner,
    workspace_service: WorkspaceSvc,
    payment_service: PaymentSvc,
    data: RequestInvoiceRequest | None = None,
) -> LegalEntityProfileResponse:
    """Выставляет счёт на оплату по безналу. При указанном `plan_id` счёт формируется автоматически, иначе заявка уходит менеджеру. Требует заполненных реквизитов юр. лица (иначе 400)."""
    body = data or RequestInvoiceRequest()
    if wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER) and (plan_id := body.plan_id) is not None:
        try:
            await payment_service.create_invoice_for_subscription(
                workspace_id=ws.workspace_id,
                plan_id=plan_id,
                billing_interval=body.billing_interval,
                is_renewal=False,
                subscription_id=None,
            )
        except PaymentRequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.detail,
            ) from exc

        profile = await workspace_service.get_legal_entity_profile(ws.workspace_id)
        if profile is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Профиль юр. лица не найден")
        logger.info(
            f"Wire invoice auto-issued via {CONFIG.PRIMARY_WIRE_PROVIDER.value} for workspace {ws.workspace_id}"
        )
        return await payment_service.build_legal_entity_profile_response(profile)

    profile = await workspace_service.mark_invoice_requested(ws.workspace_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Перед запросом счёта заполните реквизиты юридического лица",
        )

    workspace = await workspace_service.get_workspace_by_id(ws.workspace_id)
    await send_invoice_request_notification_task.kiq(
        workspace_id=str(ws.workspace_id),
        workspace_name=workspace.name if workspace else "(unknown)",
        entity_name=profile.entity_name,
        tax_id=profile.tax_id,
        contact_email=profile.contact_email,
        requester_email=user.email,
    )
    logger.info(f"Invoice request queued (manual fallback) for workspace {ws.workspace_id}")

    return await payment_service.build_legal_entity_profile_response(profile)


@router.post("/request-sbp-payment")
async def request_sbp_payment(
    data: SbpPaymentRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> SbpPaymentResponse:
    """Возвращает ссылку и QR-код СБП для мгновенной оплаты подписки. 503, если оплата через СБП временно недоступна."""
    if not wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Оплата через СБП временно недоступна. Используйте онлайн-оплату или классический безналичный расчёт",
        )

    try:
        payment, deeplink = await payment_service.create_sbp_payment_for_subscription(
            workspace_id=ws.workspace_id,
            plan_id=data.plan_id,
            billing_interval=data.billing_interval,
        )
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc

    if payment.provider_transaction_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось подтвердить создание платежа через СБП. Повторите попытку",
        )

    return SbpPaymentResponse(
        payment_id=payment.id,
        qr_id=payment.provider_transaction_id,
        deeplink=deeplink,
        amount=payment.amount,
    )
