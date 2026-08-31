import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.integration import IntegrationStatusEnum
from src.infrastructure.db import db_context
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationOutcome,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.credentials import load_integration_context
from src.models.integration import IntegrationConnection
from src.services.integration_state import set_connection_status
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
    workspace_id: UUID,
    tool_name: str,
    arguments: dict[str, Any],
    enabled_connection_ids: list[UUID] | None = None,
) -> IntegrationOutcome | None:
    spec = registry.find_by_tool_name(tool_name)
    if spec is None:
        return None

    async with db_context() as db:
        connection = await resolve_connection_for_tool(db, workspace_id, tool_name, enabled_connection_ids)
        if connection is None:
            return IntegrationOutcome.declined(
                "Эта возможность сейчас недоступна. Скажи собеседнику, что запишешь просьбу и её передадут сотруднику."
            )

        connection_id = connection.id

        try:
            context = await load_integration_context(db, workspace_id, connection_id)
        except IntegrationAuthError as e:
            await _flip_status(db, connection, IntegrationStatusEnum.NEEDS_REAUTH, str(e))
            logger.warning(
                f"integration_credentials_invalid: provider={spec.provider.value} connection={connection_id}: {e}"
            )
            return IntegrationOutcome.declined(_stale_credentials_message(spec.provider.value))
        except LookupError:
            return IntegrationOutcome.declined(
                "Эта возможность сейчас недоступна. Скажи собеседнику, что запишешь просьбу и её передадут сотруднику."
            )

    try:
        return await spec.executor(context, tool_name, arguments)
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
        await _flip_connection_status(connection_id, IntegrationStatusEnum.ERROR, str(e))
        logger.exception(
            f"integration_executor_failed: provider={spec.provider.value} tool={tool_name} connection={connection_id}",
        )
        return IntegrationOutcome.declined(
            "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
        )
    except Exception as e:
        await _flip_connection_status(connection_id, IntegrationStatusEnum.ERROR, repr(e))
        logger.exception(
            f"integration_executor_unexpected: provider={spec.provider.value} tool={tool_name} connection={connection_id}",
        )
        return IntegrationOutcome.declined(
            "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
        )


def _stale_credentials_message(provider_label: str) -> str:
    # The CALLER hears the model's retelling of this, so it must never address the workspace owner or name a
    # vendor slug — «переподключите интеграцию в личном кабинете» was an admin instruction reaching a stranger.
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
