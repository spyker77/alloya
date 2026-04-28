import logging
import re
from typing import Any

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    ProviderSpec,
)
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.iiko.tools import (
    CREATE_GUEST,
    FIND_CUSTOMER,
    IIKO_TOOL_PREFIX,
    IIKO_TOOLS,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="api_login",
            label_i18n_key="integrations_iiko_field_api_login",
            kind="secret",
            help_i18n_key="integrations_iiko_field_api_login_help",
        ),
    ),
)


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    api_login = str(credentials.get("api_login") or "").strip()
    if not api_login:
        raise IntegrationConfigError("api_login is required")

    client = IikoCloudClient(api_login=api_login)
    organizations = await client.list_organizations()
    if not organizations:
        # An apiLogin that authenticates but exposes zero organisations is
        # almost always a mis-provisioned account in iikoWeb. Treat it as an
        # auth failure so the user re-checks their credentials.
        raise IntegrationAuthError("iiko apiLogin authenticated but no organisations were returned")

    first = organizations[0]
    organization_id = str(first.get("id") or "").strip()
    if not organization_id:
        raise IntegrationConfigError("iiko /organizations response missing id")
    organization_name = str(first.get("name") or organization_id)

    return ConnectResult(
        external_account_id=organization_id,
        external_account_name=organization_name,
        config={
            "organization_id": organization_id,
            "organization_name": organization_name,
        },
    )


def _build_client(context: IntegrationContext) -> IikoCloudClient:
    api_login = context.credentials.get("api_login")
    if not api_login:
        raise IntegrationConfigError("iiko connection is missing api_login")
    return IikoCloudClient(api_login=str(api_login))


def _organization_id(context: IntegrationContext) -> str:
    organization_id = context.config.get("organization_id")
    if not organization_id:
        raise IntegrationConfigError("iiko connection is missing organization_id")
    return str(organization_id)


def _normalise_phone(phone: str) -> str:
    # iiko matches phones as opaque strings — collapse to digits, preserve leading `+`.
    if not phone:
        return ""
    has_plus = phone.lstrip().startswith("+")
    digits = re.sub(r"\D+", "", phone)
    if not digits:
        return ""
    return f"+{digits}" if has_plus else digits


async def _run_find_customer(client: IikoCloudClient, context: IntegrationContext, args: dict[str, Any]) -> str:
    phone = _normalise_phone(args.get("phone") or "")
    if not phone:
        raise IntegrationConfigError("phone is required")

    customer = await client.find_customer_by_phone(_organization_id(context), phone)
    if customer is None:
        return f"Гость с номером {phone} не найден в iiko."

    name_bits = [
        str(customer.get("name") or "").strip(),
        str(customer.get("surName") or "").strip(),
    ]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    return f"Найден гость: {full_name} (id={customer.get('id')})."


async def _run_create_guest(client: IikoCloudClient, context: IntegrationContext, args: dict[str, Any]) -> str:
    first_name = (args.get("first_name") or "").strip()
    phone = _normalise_phone(args.get("phone") or "")
    if not first_name or not phone:
        raise IntegrationConfigError("first_name and phone are required to create a guest")

    last_name = (args.get("last_name") or "").strip() or None
    customer_id = await client.create_or_update_customer(
        _organization_id(context),
        phone=phone,
        name=first_name,
        surname=last_name,
    )
    return f"Гость сохранён в iiko. id={customer_id}."


_TOOL_HANDLERS = {
    FIND_CUSTOMER.name: _run_find_customer,
    CREATE_GUEST.name: _run_create_guest,
}


async def execute_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown iiko tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, context, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.IIKO,
    name_i18n_key="integrations_iiko_name",
    description_i18n_key="integrations_iiko_description",
    auth_method=AUTH_METHOD,
    tool_prefix=IIKO_TOOL_PREFIX,
    tools=IIKO_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
