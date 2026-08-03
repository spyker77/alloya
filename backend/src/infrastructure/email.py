import logging
from typing import Any

import httpx2
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_random_exponential

from src.config import CONFIG

logger = logging.getLogger(__name__)

UNIONE_API_URL = "https://goapi.unisender.ru/ru/transactional/api/v1/email/send.json"
FROM_NAME = "аллоя"

EMAIL_MAX_RETRIES = 3
EMAIL_MIN_WAIT = 1  # seconds
EMAIL_MAX_WAIT = 10  # seconds


def _is_retryable(exc: BaseException) -> bool:
    # 429/5xx are transient; other 4xx are deterministic (bad key, bad payload) — retrying burns time.
    if isinstance(exc, httpx2.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    return isinstance(exc, httpx2.TransportError | OSError)


async def send_email(to: str | list[str], subject: str, html: str, reply_to: str | None = None) -> bool:
    if not CONFIG.EMAIL_ENABLED:
        return False

    if not CONFIG.UNIONE_API_KEY:
        logger.warning("UNIONE_API_KEY not configured, skipping email send")
        return False

    recipients = [to] if isinstance(to, str) else to
    if not recipients:
        logger.warning("No recipients provided for email")
        return False

    body: dict[str, Any] = {
        "message": {
            "recipients": [{"email": addr} for addr in recipients],
            "body": {"html": html},
            "subject": subject,
            "from_email": CONFIG.EMAIL_HELLO,
            "from_name": FROM_NAME,
        },
    }
    if reply_to:
        body["message"]["reply_to"] = reply_to

    try:

        @retry(
            stop=stop_after_attempt(EMAIL_MAX_RETRIES),
            wait=wait_random_exponential(min=EMAIL_MIN_WAIT, max=EMAIL_MAX_WAIT),
            retry=retry_if_exception(_is_retryable),
            reraise=True,
        )
        async def _send_with_retry() -> dict:
            async with httpx2.AsyncClient() as client:
                response = await client.post(
                    UNIONE_API_URL,
                    headers={"Content-Type": "application/json", "X-API-KEY": CONFIG.UNIONE_API_KEY},
                    json=body,
                    timeout=15,
                )
                response.raise_for_status()
                return response.json()

        data = await _send_with_retry()
        job_id = data.get("job_id", "n/a")
        logger.info(f"Email sent: {subject} (job_id: {job_id}, recipients: {len(recipients)})")
        return True

    except httpx2.HTTPStatusError, httpx2.TransportError, OSError:
        logger.exception(f"Failed to send email after {EMAIL_MAX_RETRIES} attempts ({subject})")
        return False
    except Exception:
        logger.exception(f"Failed to send email ({subject})")
        return False
