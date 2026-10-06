import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.integration import IntegrationStatusEnum
from src.enums.telephony import CallDirectionEnum
from src.infrastructure.db import db_context
from src.integrations import registry
from src.integrations.base import (
    VENDOR_TIMEOUT_SECONDS,
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationOutcome,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.credentials import load_integration_context
from src.models.integration import IntegrationConnection
from src.services.integration_state import set_connection_status
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

INTEGRATION_EXECUTION_TIMEOUT_SECONDS = VENDOR_TIMEOUT_SECONDS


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
    result = await db.execute(stmt.limit(2))
    connections = result.scalars().all()
    if len(connections) > 1:
        raise IntegrationConfigError("Select exactly one connection per provider for this assistant")
    return connections[0] if connections else None


async def prepare_integration_tool(
    workspace_id: UUID,
    tool_name: str,
    enabled_connection_ids: list[UUID] | None,
    direction: CallDirectionEnum | None,
    is_current: Callable[[], bool],
) -> IntegrationContext | IntegrationOutcome | None:
    spec = registry.find_by_tool_name(tool_name)
    if spec is None:
        return None

    async with db_context() as db:
        try:
            connection = await resolve_connection_for_tool(db, workspace_id, tool_name, enabled_connection_ids)
        except IntegrationConfigError:
            return (
                IntegrationOutcome.declined("Не удалось определить нужный филиал. Предложи соединить с сотрудником")
                if is_current()
                else None
            )
        if not is_current():
            return None
        if connection is None:
            return IntegrationOutcome.declined(
                "Эта возможность сейчас недоступна. Скажи собеседнику, что запишешь просьбу и её передадут сотруднику."
            )

        connection_id = connection.id

        try:
            context = await load_integration_context(db, workspace_id, connection_id)
        except IntegrationAuthError as e:
            if not is_current():
                return None
            await _flip_status(db, connection, IntegrationStatusEnum.NEEDS_REAUTH, str(e))
            logger.warning(
                f"integration_credentials_invalid: provider={spec.provider.value} connection={connection_id}: {e}"
            )
            return IntegrationOutcome.declined(_stale_credentials_message(spec.provider.value))
        except LookupError:
            if not is_current():
                return None
            return IntegrationOutcome.declined(
                "Эта возможность сейчас недоступна. Скажи собеседнику, что запишешь просьбу и её передадут сотруднику."
            )

    return replace(context, direction=direction) if is_current() else None


async def refresh_integration_context(
    context: IntegrationContext,
    is_current: Callable[[], bool],
) -> IntegrationContext | None:
    if not is_current():
        return None
    try:
        async with db_context() as db:
            refreshed = await load_integration_context(db, context.workspace_id, context.connection_id)
    except Exception:
        logger.warning(f"integration_target_unavailable: connection={context.connection_id}")
        return None
    if (
        not is_current()
        or refreshed.provider != context.provider
        or refreshed.config != context.config
        or refreshed.credentials != context.credentials
    ):
        return None
    return replace(refreshed, direction=context.direction)


async def dispatch_integration_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
    is_current: Callable[[], bool],
) -> IntegrationOutcome | None:
    spec = registry.find_by_tool_name(tool_name)
    if spec is None or spec.provider != context.provider:
        return None
    connection_id = context.connection_id
    writes_external = any(tool.name == tool_name and tool.writes_external for tool in spec.tools)
    try:
        if not is_current():
            return None
        async with asyncio.timeout(INTEGRATION_EXECUTION_TIMEOUT_SECONDS):
            return await spec.executor(context, tool_name, arguments)
    except TimeoutError as e:
        logger.warning(f"integration_executor_timeout: provider={spec.provider.value} tool={tool_name}")
        if writes_external:
            raise IntegrationOutcomeUnknownError("Integration write deadline expired; outcome unknown") from e
        return IntegrationOutcome.declined(
            "Сейчас проверить не получилось. Скажи собеседнику прямо и предложи помощь сотрудника"
        )
    except IntegrationAuthError as e:
        await _flip_connection_status(connection_id, IntegrationStatusEnum.NEEDS_REAUTH, str(e))
        return IntegrationOutcome.declined(_stale_credentials_message(spec.provider.value))
    except IntegrationRateLimitError as e:
        retry_msg = ""
        if e.retry_after_seconds:
            retry_msg = f" Можно попробовать снова примерно через {e.retry_after_seconds} секунд."
        return IntegrationOutcome.declined(
            "Сейчас проверить не выходит. Скажи собеседнику об этом и предложи записать просьбу для сотрудника."
            + retry_msg
        )
    except IntegrationBusinessError as e:
        return IntegrationOutcome.declined(str(e))
    except IntegrationConfigError as e:
        logger.warning(f"integration_config_invalid: provider={spec.provider.value} tool={tool_name}: {e}")
        return IntegrationOutcome.declined(
            "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
        )
    except IntegrationNotFoundError as e:
        logger.warning(f"integration_not_found: provider={spec.provider.value} tool={tool_name}: {e}")
        return IntegrationOutcome.declined(
            "Ничего подходящего не найдено. Скажи собеседнику и уточни, что именно он ищет."
        )
    except IntegrationTransientError as e:
        logger.warning(f"integration_transient_failure: provider={spec.provider.value} tool={tool_name}: {e}")
        raise
    except IntegrationError as e:
        if writes_external:
            raise IntegrationOutcomeUnknownError("Integration write outcome could not be determined") from e
        await _flip_connection_status(connection_id, IntegrationStatusEnum.ERROR, str(e))
        logger.exception(
            f"integration_executor_failed: provider={spec.provider.value} tool={tool_name} connection={connection_id}",
        )
        return IntegrationOutcome.declined(
            "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
        )
    except Exception as e:
        if writes_external:
            raise IntegrationOutcomeUnknownError("Integration write outcome could not be determined") from e
        await _flip_connection_status(connection_id, IntegrationStatusEnum.ERROR, repr(e))
        logger.exception(
            f"integration_executor_unexpected: provider={spec.provider.value} tool={tool_name} connection={connection_id}",
        )
        return IntegrationOutcome.declined(
            "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
        )


def _stale_credentials_message(provider_label: str) -> str:
    return (
        "Прямо сейчас записать это не получится. Скажи собеседнику, что этим займётся сотрудник, "
        "и предложи передать ему сообщение. Не упоминай системы, доступы и личный кабинет."
    )


async def _flip_status(
    db: AsyncSession,
    connection: IntegrationConnection,
    new_status: IntegrationStatusEnum,
    error: str,
) -> None:
    set_connection_status(connection, new_status, error)
    connection.last_error = error[:1000]
    connection.last_health_check_at = utcnow()
    try:
        await db.commit()
    except Exception:
        logger.exception(f"integration_status_flip_failed: connection={connection.id}")
        await db.rollback()


async def _flip_connection_status(connection_id: UUID, new_status: IntegrationStatusEnum, error: str) -> None:
    async with db_context() as db:
        connection = await db.get(IntegrationConnection, connection_id)
        if connection is None:
            return
        await _flip_status(db, connection, new_status, error)
