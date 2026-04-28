import logging

from fastapi import APIRouter

from src.dependencies import WorkspaceUser
from src.enums.assistant import AgentRoleEnum
from src.schemas.campaign import RoleDefinitionResponse, RolesListResponse
from src.schemas.role_config import ROLE_CONFIGS, RoleConfig

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/roles", tags=["roles"])


def _config_to_response(config: RoleConfig) -> RoleDefinitionResponse:
    # Pass enum instances directly — the schema fields are now typed
    # against the same enums, and Pydantic serialises ``StrEnum`` members
    # to their string value so the wire format stays identical.
    return RoleDefinitionResponse(
        role=config.role,
        name=config.name,
        description=config.description,
        icon=config.icon,
        use_case=config.use_case,
        default_prompt=config.default_prompt,
        default_first_message=config.default_first_message,
        default_first_message_mode=config.default_first_message_mode,
        default_voice=config.default_voice,
        default_language=config.default_language,
        default_temperature=config.default_temperature,
        default_enabled_builtin_tools=list(config.default_enabled_builtin_tools),
        default_vad_mode=config.default_vad_mode,
        default_silence_timeout_seconds=config.default_silence_timeout_seconds,
        default_max_duration_seconds=config.default_max_duration_seconds,
        default_voicemail_detection=config.default_voicemail_detection,
        default_voicemail_action=config.default_voicemail_action,
        default_auto_retry_enabled=config.default_auto_retry_enabled,
        default_max_retry_attempts=config.default_max_retry_attempts,
        default_retry_delay_minutes=config.default_retry_delay_minutes,
    )


@router.get("")
async def list_roles(user: WorkspaceUser) -> RolesListResponse:
    """Возвращает каталог всех поддерживаемых ролей ассистента с преднастроенными параметрами."""
    roles = [_config_to_response(config) for config in ROLE_CONFIGS.values()]
    return RolesListResponse(roles=roles)


@router.get("/{role_type}")
async def get_role(role_type: AgentRoleEnum, user: WorkspaceUser) -> RoleDefinitionResponse:
    """Возвращает детальную конфигурацию роли (промпт, голос, инструменты и т.д.) для использования как шаблон."""
    config = ROLE_CONFIGS[role_type]
    return _config_to_response(config)
