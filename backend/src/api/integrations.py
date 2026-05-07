from uuid import UUID

from fastapi import APIRouter, Request, status

from src.dependencies import IntegrationSvc, WorkspaceAdmin, WorkspaceUser
from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.schemas.integration import (
    IntegrationAuthFieldSchema,
    IntegrationAuthMethodSchema,
    IntegrationConnectionCreateRequest,
    IntegrationConnectionListResponse,
    IntegrationConnectionResponse,
    IntegrationConnectionUpdateRequest,
    IntegrationProviderListResponse,
    IntegrationProviderSchema,
    IntegrationToolSchema,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


def _serialize_provider_spec(spec) -> IntegrationProviderSchema:
    return IntegrationProviderSchema(
        provider=spec.provider,
        name_i18n_key=spec.name_i18n_key,
        description_i18n_key=spec.description_i18n_key,
        auth_method=IntegrationAuthMethodSchema(
            type=spec.auth_method.type,
            fields=[
                IntegrationAuthFieldSchema(
                    key=field.key,
                    label_i18n_key=field.label_i18n_key,
                    kind=field.kind,
                    placeholder=field.placeholder,
                    help_i18n_key=field.help_i18n_key,
                    required=field.required,
                )
                for field in spec.auth_method.fields
            ],
        ),
        tool_prefix=spec.tool_prefix,
        tools=[
            IntegrationToolSchema(
                name=t.name,
                description=t.description,
                parameters=t.parameters,
            )
            for t in spec.tools
        ],
        marketplace_listing_url=spec.marketplace_listing_url,
    )


@router.get("/providers")
async def list_providers(_user: WorkspaceUser) -> IntegrationProviderListResponse:
    """Возвращает каталог поддерживаемых провайдеров интеграций (Bitrix24, amoCRM, RetailCRM и т.д.) со схемами их параметров."""
    return IntegrationProviderListResponse(items=[_serialize_provider_spec(spec) for spec in registry.all_providers()])


@router.get("/connections")
async def list_connections(
    user: WorkspaceUser,
    service: IntegrationSvc,
) -> IntegrationConnectionListResponse:
    """Возвращает активные подключения к внешним сервисам рабочего пространства. Секретные поля credentials маскируются."""
    items = await service.list_connections(user.workspace_id)
    return IntegrationConnectionListResponse(items=items)


@router.post("/connections", status_code=status.HTTP_201_CREATED)
async def create_connection(
    payload: IntegrationConnectionCreateRequest,
    user: WorkspaceAdmin,
    service: IntegrationSvc,
) -> IntegrationConnectionResponse:
    """
    Создаёт подключение к внешнему сервису. Структура `credentials` зависит
    от провайдера — сверяйтесь со списком провайдеров. Секреты сохраняются
    в зашифрованном виде и в ответе не возвращаются.
    """
    connection = await service.create_connection(
        workspace_id=user.workspace_id,
        provider=payload.provider,
        display_name=payload.display_name,
        credentials=payload.credentials,
    )
    return connection


@router.patch("/connections/{connection_id}")
async def update_connection(
    connection_id: UUID,
    payload: IntegrationConnectionUpdateRequest,
    user: WorkspaceAdmin,
    service: IntegrationSvc,
) -> IntegrationConnectionResponse:
    """Обновляет имя или credentials подключения. Сменить провайдера нельзя — удалите и создайте заново."""
    connection = await service.update_connection(
        workspace_id=user.workspace_id,
        connection_id=connection_id,
        display_name=payload.display_name,
        credentials=payload.credentials,
    )
    return connection


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    connection_id: UUID,
    user: WorkspaceAdmin,
    service: IntegrationSvc,
) -> None:
    """Удаляет подключение. Ассистенты, использовавшие его как инструмент, больше не смогут вызывать связанные действия."""
    await service.delete_connection(workspace_id=user.workspace_id, connection_id=connection_id)


@router.get("/{provider}/install/callback", status_code=status.HTTP_201_CREATED)
async def marketplace_install_callback(
    provider: IntegrationProviderEnum,
    request: Request,
    user: WorkspaceAdmin,
    service: IntegrationSvc,
    salon_id: str | None = None,
    user_data: str | None = None,
    user_data_sign: str | None = None,
) -> IntegrationConnectionResponse:
    """Принимает редирект от маркетплейса провайдера и активирует connection в рабочем пространстве.

    Параметры query строки документированы выше под YCLIENTS-частный контракт
    (`salon_id` + `user_data` + `user_data_sign`). На уровне реализации мы
    форвардим **все** параметры запроса в установщик — будущие провайдеры с
    другим набором параметров сразу заработают, а HMAC-подпись YCLIENTS
    считается со всего user_data, поэтому терять параметры нельзя.
    """
    # Note: the named params above exist for OpenAPI typing only; the installer
    # itself reads from query_params so any extra fields a provider appends are
    # passed through verbatim.
    _ = salon_id, user_data, user_data_sign
    return await service.install_from_marketplace(
        workspace_id=user.workspace_id,
        provider=provider,
        query_params=dict(request.query_params),
    )
