import logging

from src.enums.integration import IntegrationStatusEnum
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def set_connection_status(
    connection: IntegrationConnection,
    to_status: IntegrationStatusEnum,
    reason: str,
) -> bool:
    if connection.status == to_status:
        return False

    previous = connection.status
    connection.status = to_status
    connection.status_changed_at = utcnow()
    connection.status_reason = reason[:255]
    logger.info(f"Integration {connection.id} {previous.value} → {to_status.value} ({reason})")
    return True
