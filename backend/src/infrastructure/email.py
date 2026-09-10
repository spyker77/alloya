import logging
from email.utils import formataddr
from typing import Any

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import ClientError

from src.config import CONFIG

logger = logging.getLogger(__name__)

FROM_NAME = "аллоя"
EMAIL_CLIENT_CONFIG = AioConfig(
    connect_timeout=5,
    read_timeout=15,
    retries={"mode": "standard", "total_max_attempts": 3},
)


async def send_email(to: str | list[str], subject: str, html: str, reply_to: str | None = None) -> bool:
    if not CONFIG.EMAIL_ENABLED:
        return False

    if not CONFIG.POSTBOX_ACCESS_KEY or not CONFIG.POSTBOX_SECRET_KEY:
        logger.error("Postbox credentials are not configured")
        return False

    recipients = list(dict.fromkeys([to] if isinstance(to, str) else to))
    if not recipients:
        logger.warning("No recipients provided for email")
        return False

    request: dict[str, Any] = {
        "FromEmailAddress": formataddr((FROM_NAME, CONFIG.EMAIL_HELLO)),
        "Destination": {"ToAddresses" if len(recipients) == 1 else "BccAddresses": recipients},
        "Content": {
            "Simple": {
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Html": {"Data": html, "Charset": "UTF-8"}},
            },
        },
    }
    if reply_to:
        request["ReplyToAddresses"] = [reply_to]

    try:
        async with get_session().create_client(
            "sesv2",
            endpoint_url=CONFIG.POSTBOX_ENDPOINT,
            region_name=CONFIG.POSTBOX_REGION,
            aws_access_key_id=CONFIG.POSTBOX_ACCESS_KEY,
            aws_secret_access_key=CONFIG.POSTBOX_SECRET_KEY,
            config=EMAIL_CLIENT_CONFIG,
        ) as client:
            response = await client.send_email(**request)

        message_id = response.get("MessageId")
        if not message_id:
            logger.error("Postbox returned no message ID")
            return False
        logger.info(f"Email accepted by Postbox (message_id={message_id}, recipients={len(recipients)})")
        return True
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        code = exc.response.get("Error", {}).get("Code")
        logger.error(f"Postbox rejected email (status={status}, code={code}, recipients={len(recipients)})")
        return False
    except Exception as exc:
        logger.error(f"Postbox email submission failed ({type(exc).__name__}, recipients={len(recipients)})")
        return False
