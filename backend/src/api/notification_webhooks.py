import hmac
import logging
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response, status

from src.config import CONFIG
from src.dependencies import NotificationSvc
from src.enums.notification import NotificationChannelKindEnum

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook/notifications", tags=["notification-webhook"])


def _verify_secret(provided: str | None, expected: str) -> None:
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid_webhook_secret")


def _extract_start_token(text: str | None) -> str | None:
    # Bot only listens for `/start <token>` to complete enrollments; real replies are ignored.
    if not text:
        return None
    parts = text.strip().split(maxsplit=1)
    if len(parts) != 2:
        return None
    # Telegram clients sometimes append @bot_username to /start; accept either.
    if parts[0].lower() not in {"/start", "/start@"} and not parts[0].lower().startswith("/start@"):
        return None
    return parts[1].strip() or None


@router.post("/telegram", status_code=status.HTTP_200_OK, response_class=Response)
async def telegram_webhook(
    request: Request,
    notification_service: NotificationSvc,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> None:
    """Завершает подключение Telegram для уведомлений: по команде `/start <код>` привязывает чат к каналу. Остальные сообщения игнорируются."""
    _verify_secret(x_telegram_bot_api_secret_token, CONFIG.TELEGRAM_WEBHOOK_SECRET)

    update: dict[str, Any] = await request.json()
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = message.get("text")
    token = _extract_start_token(text)

    if token is None or chat_id is None:
        # Not an enrollment — ack so Telegram stops retrying.
        return

    binding = await notification_service.complete_enrollment(
        kind=NotificationChannelKindEnum.TELEGRAM,
        token=token,
        destination=str(chat_id),
    )
    if binding is None:
        logger.info(f"telegram_enrollment_token_invalid_or_expired chat_id={chat_id}")


@router.post("/max", status_code=status.HTTP_200_OK, response_class=Response)
async def max_webhook(
    request: Request,
    notification_service: NotificationSvc,
    x_max_bot_api_secret: str | None = Header(default=None),
) -> None:
    """Завершает подключение MAX для уведомлений: по команде `/start <код>` привязывает чат к каналу. Остальные сообщения игнорируются."""
    _verify_secret(x_max_bot_api_secret, CONFIG.MAX_WEBHOOK_SECRET)

    update: dict[str, Any] = await request.json()
    # MAX delivers ``message_created`` updates with a body shaped like
    # ``{"update_type":"message_created","message":{"sender":{"user_id":...},"body":{"text":...}}}``.
    message = update.get("message") or {}
    sender = message.get("sender") or {}
    body = message.get("body") or {}
    user_id = sender.get("user_id")
    text = body.get("text")
    token = _extract_start_token(text)

    if token is None or user_id is None:
        return

    binding = await notification_service.complete_enrollment(
        kind=NotificationChannelKindEnum.MAX,
        token=token,
        destination=str(user_id),
    )
    if binding is None:
        logger.info(f"max_enrollment_token_invalid_or_expired user_id={user_id}")
