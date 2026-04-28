import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.integration import IntegrationStatusEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.credentials import load_integration_context
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


async def resolve_connection_for_tool(
    db: AsyncSession,
    workspace_id: UUID,
    tool_name: str,
    enabled_connection_ids: list[UUID] | None = None,
) -> IntegrationConnection | None:
    spec = registry.find_by_tool_name(tool_name)
    if spec is None:
        return None

    stmt = select(IntegrationConnection).where(
        IntegrationConnection.workspace_id == workspace_id,
        IntegrationConnection.provider == spec.provider,
        IntegrationConnection.status == IntegrationStatusEnum.ACTIVE,
    )
    if enabled_connection_ids is not None:
        if not enabled_connection_ids:
            return None
        stmt = stmt.where(IntegrationConnection.id.in_(enabled_connection_ids))
    stmt = stmt.order_by(IntegrationConnection.created_at)
    result = await db.execute(stmt)
    return result.scalars().first()


async def dispatch_integration_tool(
    db: AsyncSession,
    workspace_id: UUID,
    tool_name: str,
    arguments: dict[str, Any],
    enabled_connection_ids: list[UUID] | None = None,
) -> str | None:
    spec = registry.find_by_tool_name(tool_name)
    if spec is None:
        return None

    connection = await resolve_connection_for_tool(
        db,
        workspace_id,
        tool_name,
        enabled_connection_ids,
    )
    if connection is None:
        return f"Интеграция «{spec.provider.value}» не подключена."

    try:
        context = await load_integration_context(db, workspace_id, connection.id)
    except IntegrationAuthError:
        return _stale_credentials_message(spec.provider.value)
    except LookupError:
        # Race: connection deleted between resolve and load.
        return f"Интеграция «{spec.provider.value}» больше недоступна."

    try:
        return await spec.executor(context, tool_name, arguments)
    except IntegrationAuthError as exc:
        await _flip_status(db, connection, IntegrationStatusEnum.NEEDS_REAUTH, str(exc))
        return _stale_credentials_message(spec.provider.value)
    except IntegrationRateLimitError as exc:
        retry_msg = ""
        if exc.retry_after_seconds:
            retry_msg = f" Попробуйте через {exc.retry_after_seconds} секунд."
        return f"Сервис временно ограничивает запросы.{retry_msg}"
    except IntegrationConfigError as exc:
        # Don't degrade status — config errors are per-call (bad args / missing scope); connection is fine.
        return f"Не удалось выполнить запрос: {exc}"
    except IntegrationNotFoundError as exc:
        return f"Не нашёл то, что вы запросили: {exc}"
    except IntegrationTransientError:
        return "Внешний сервис сейчас недоступен. Попробуйте, пожалуйста, ещё раз через минуту."
    except IntegrationError as exc:
        await _flip_status(db, connection, IntegrationStatusEnum.ERROR, str(exc))
        logger.exception(
            "integration_executor_failed: provider=%s tool=%s connection=%s",
            spec.provider.value,
            tool_name,
            connection.id,
        )
        return "Произошла ошибка при обращении к внешнему сервису."
    except Exception as exc:
        await _flip_status(db, connection, IntegrationStatusEnum.ERROR, repr(exc))
        logger.exception(
            "integration_executor_unexpected: provider=%s tool=%s connection=%s",
            spec.provider.value,
            tool_name,
            connection.id,
        )
        return "Произошла ошибка при обращении к внешнему сервису."


def _stale_credentials_message(provider_label: str) -> str:
    return (
        f"Похоже, доступ к «{provider_label}» больше не работает. "
        f"Пожалуйста, переподключите интеграцию в личном кабинете."
    )


async def _flip_status(
    db: AsyncSession,
    connection: IntegrationConnection,
    new_status: IntegrationStatusEnum,
    error: str,
) -> None:
    connection.status = new_status
    connection.last_error = error[:1000]
    connection.last_health_check_at = utcnow()
    try:
        await db.commit()
    except Exception:
        logger.exception("integration_status_flip_failed: connection=%s", connection.id)
        await db.rollback()
