import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from src.dependencies import IdentityUser, JwtUser, UserSvc, WorkspaceSvc
from src.infrastructure.rate_limiter import RateLimiter
from src.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LoginResponse,
    RefreshResponse,
    RegisterRequest,
    ResendVerificationRequest,
    ResendVerificationResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    SwitchWorkspaceRequest,
    VerifyEmailPreviewResponse,
    VerifyEmailRequest,
)
from src.security.bot_traps import looks_like_bot
from src.security.disposable_email import is_disposable_email
from src.security.jwt import (
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    decode_refresh_token,
)
from src.security.login import resume_login, start_login
from src.security.session import rotate_user_session
from src.services.user import InvalidWorkspaceInvite
from src.taskiq.tasks.email import send_password_reset_email_task, send_verification_email_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


RESEND_VERIFICATION_RATE = 1 / 60
RESEND_VERIFICATION_BURST = 3

PASSWORD_FORGOT_RATE = 1 / 60
PASSWORD_FORGOT_BURST = 3


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    data: RegisterRequest,
    response: Response,
    user_service: UserSvc,
    workspace_service: WorkspaceSvc,
) -> LoginResponse:
    """
    Регистрирует нового пользователя и возвращает пару токенов. При указании
    `invite_code` пользователь сразу присоединяется к приглашающему рабочему
    пространству, иначе создаётся новое.
    """
    if reason := looks_like_bot(data):
        # Same generic message as every other rejection here — no learning signal for a script.
        logger.warning(f"Registration blocked: bot trap {reason}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Регистрацию не удалось завершить")

    if is_disposable_email(data.email):
        # Same generic message as the duplicate-email path — don't teach abusers the blocklist.
        logger.warning(f"Registration blocked: disposable email domain {data.email.rsplit('@', 1)[-1]}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Регистрацию не удалось завершить")

    existing = await user_service.get_user_by_email(data.email)
    if existing:
        # Generic message to prevent user enumeration (don't reveal that the email is taken).
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Регистрацию не удалось завершить")

    try:
        user = await user_service.create_user(
            email=data.email,
            password=data.password,
            name=data.name,
            invite_code=data.invite_code,
            marketing_consent=data.marketing_consent,
            referral_code=data.referral_code,
            attribution=data.attribution,
        )
    except InvalidWorkspaceInvite as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Приглашение недействительно, просрочено или уже использовано",
        ) from exc
    logger.info(f"Registered new user {user.id}")

    try:
        await send_verification_email_task.kiq(
            to_email=user.email,
            verify_token=user_service.create_verification_token(user),
        )
    except Exception:
        logger.warning(f"Could not enqueue verification email for user {user.id}", exc_info=True)

    login_result = await start_login(user, workspace_service)
    access_token = rotate_user_session(response, login_result.user, login_result.active_workspace_id)

    return LoginResponse(
        access_token=access_token,
        active_workspace_id=login_result.active_workspace_id,
        user=login_result.user,
    )


@router.post("/login")
async def login(
    data: LoginRequest,
    response: Response,
    user_service: UserSvc,
    workspace_service: WorkspaceSvc,
) -> LoginResponse:
    """
    Аутентифицирует пользователя по адресу почты и паролю. Возвращает короткоживущий
    `access_token` и устанавливает HttpOnly-cookie с refresh-токеном.
    """
    user = await user_service.authenticate_user(data.email, data.password)

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверная почта или пароль")

    login_result = await start_login(user, workspace_service)
    access_token = rotate_user_session(response, login_result.user, login_result.active_workspace_id)
    logger.info(f"User {user.id} logged in")

    return LoginResponse(
        access_token=access_token,
        active_workspace_id=login_result.active_workspace_id,
        user=login_result.user,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> None:
    """Стирает refresh-cookie. Access-токен на стороне клиента нужно выбросить самостоятельно."""
    clear_refresh_cookie(response)


@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    user_service: UserSvc,
    workspace_service: WorkspaceSvc,
) -> RefreshResponse:
    """
    Выдаёт новый access-токен по refresh-cookie. Смена пароля или выход
    инвалидирует ранее выданные refresh-токены.
    """
    token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Токен обновления не предоставлен")

    result = decode_refresh_token(token)
    if not result:
        clear_refresh_cookie(response)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Недействительный или просроченный токен обновления"
        )

    user_id, version = result.user_id, result.token_version

    user = await user_service.get_user_by_id(user_id)
    if not user or not user.is_active:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Пользователь не найден или неактивен")

    if user.token_version != version:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Токен был отозван")

    preferred_workspace_id = result.active_workspace_id if result.scope is not None else None
    login_result = await resume_login(user, workspace_service, preferred_workspace_id)
    new_access_token = rotate_user_session(response, login_result.user, login_result.active_workspace_id)

    return RefreshResponse(access_token=new_access_token, active_workspace_id=login_result.active_workspace_id)


@router.post("/switch-workspace")
async def switch_workspace(
    data: SwitchWorkspaceRequest,
    response: Response,
    user: JwtUser,
    workspace_service: WorkspaceSvc,
) -> LoginResponse:
    """
    Делает указанное рабочее пространство активным и выдаёт новую пару токенов.
    Доступно только пространствам, участником которых является пользователь.
    """
    login_result = await start_login(user, workspace_service, workspace_id=data.workspace_id)
    access_token = rotate_user_session(response, login_result.user, login_result.active_workspace_id)
    logger.info(f"User {user.id} switched to workspace {login_result.active_workspace_id}")

    return LoginResponse(
        access_token=access_token,
        active_workspace_id=login_result.active_workspace_id,
        user=login_result.user,
    )


@router.post("/password/change", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(data: ChangePasswordRequest, current_user: IdentityUser, user_service: UserSvc) -> None:
    """
    Меняет пароль текущего пользователя. Требует ввода текущего пароля и
    инвалидирует все ранее выданные refresh-токены.
    """
    success = await user_service.verify_and_update_password(
        current_user.id,
        current_password=data.current_password,
        new_password=data.new_password,
    )

    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Текущий пароль неверный")


@router.post("/verify-email/preview")
async def preview_verification(data: VerifyEmailRequest, user_service: UserSvc) -> VerifyEmailPreviewResponse:
    """
    Проверяет ссылку подтверждения и возвращает адрес, которому она принадлежит, чтобы страница могла
    его показать. Ничего не меняет: почтовые сканеры, открывающие ссылки, не подтверждают адрес.
    Токен приходит телом, а не путём: путь оседает в журналах прокси и в истории браузера.
    """
    email = await user_service.verified_email_for_token(data.token)
    if email is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ссылка недействительна или устарела. Запросите новую",
        )
    return VerifyEmailPreviewResponse(email=email)


@router.post("/verify-email")
async def verify_email(data: VerifyEmailRequest, user_service: UserSvc) -> ResendVerificationResponse:
    """
    Подтверждает адрес по токену из письма. Повторное подтверждение безвредно: адрес уже
    подтверждён, ответ тот же.
    """
    user = await user_service.confirm_email(data.token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ссылка недействительна или устарела. Запросите новую",
        )
    return ResendVerificationResponse(message="Почта подтверждена.")


@router.post("/resend-verification", status_code=status.HTTP_202_ACCEPTED)
async def resend_verification(data: ResendVerificationRequest, user_service: UserSvc) -> ResendVerificationResponse:
    """
    Отправляет письмо подтверждения ещё раз. Ответ одинаковый для любого адреса —
    защита от перебора пользователей.
    """
    allowed, _ = await RateLimiter.acquire(
        f"resend_verification:{data.email.lower()}",
        RESEND_VERIFICATION_RATE,
        RESEND_VERIFICATION_BURST,
    )
    if allowed:
        user = await user_service.get_user_by_email(data.email)
        if user and user.is_active and user.email_verified_at is None:
            try:
                await send_verification_email_task.kiq(
                    to_email=user.email, verify_token=user_service.create_verification_token(user)
                )
            except Exception:
                logger.warning(f"Could not enqueue verification email for user {user.id}", exc_info=True)

    return ResendVerificationResponse(message="Если адрес ждёт подтверждения, мы отправили новое письмо.")


@router.post("/password/forgot")
async def forgot_password(data: ForgotPasswordRequest, user_service: UserSvc) -> ForgotPasswordResponse:
    """
    Отправляет письмо для сброса пароля. Ответ не раскрывает, существует ли
    учётная запись с такой почтой.
    """
    try:
        allowed, _ = await RateLimiter.acquire(
            f"password_forgot:{data.email.lower()}",
            PASSWORD_FORGOT_RATE,
            PASSWORD_FORGOT_BURST,
        )
    except Exception:
        logger.warning("Rate limiter unavailable for password recovery; letting the request through", exc_info=True)
        allowed = True

    if allowed:
        raw_token = await user_service.create_reset_token(data.email)
        if raw_token:
            try:
                await send_password_reset_email_task.kiq(to_email=data.email, reset_token=raw_token)
            except Exception:
                logger.warning("Could not enqueue password reset email", exc_info=True)

    return ForgotPasswordResponse(
        message="Если аккаунт с такой почтой существует, мы отправили ссылку для сброса пароля"
    )


@router.post("/password/reset")
async def reset_password(data: ResetPasswordRequest, user_service: UserSvc) -> ResetPasswordResponse:
    """
    Устанавливает новый пароль по токену из письма «forgot». Токен одноразовый
    и имеет ограниченный срок действия.
    """
    success = await user_service.reset_password_with_token(data.token, data.password)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недействительная или просроченная ссылка. Запросите новую",
        )

    return ResetPasswordResponse(message="Пароль успешно сброшен.")
