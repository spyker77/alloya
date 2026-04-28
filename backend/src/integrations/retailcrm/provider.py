import logging
from typing import Any

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
    ProviderSpec,
)
from src.integrations.retailcrm.client import RetailcrmClient
from src.integrations.retailcrm.tools import (
    CREATE_ORDER,
    FIND_CUSTOMER,
    LOG_CALL_NOTE,
    RETAILCRM_TOOL_PREFIX,
    RETAILCRM_TOOLS,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="subdomain",
            label_i18n_key="integrations_retailcrm_field_subdomain",
            kind="text",
            placeholder="acme",
            help_i18n_key="integrations_retailcrm_field_subdomain_help",
        ),
        AuthField(
            key="api_key",
            label_i18n_key="integrations_retailcrm_field_api_key",
            kind="secret",
            help_i18n_key="integrations_retailcrm_field_api_key_help",
        ),
    ),
)


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    subdomain = str(credentials.get("subdomain") or "").strip()
    api_key = str(credentials.get("api_key") or "").strip()
    if not subdomain:
        raise IntegrationConfigError("subdomain is required")
    if not api_key:
        raise IntegrationConfigError("api_key is required")

    client = RetailcrmClient(subdomain=subdomain, api_key=api_key)
    creds = await client.get_credentials()

    # retailCRM /credentials returns the available scopes and sites; a valid
    # API key is enough for the success flag, but we also probe /reference/sites
    # to pick a default site code so the executor doesn't need to ask later.
    if creds.get("success") is False:
        raise IntegrationAuthError(f"retailCRM rejected credentials: {creds.get('errorMsg') or 'unknown error'}")

    try:
        sites = await client.list_sites()
    except IntegrationNotFoundError:
        sites = []

    default_site_code: str | None = None
    default_site_name: str | None = None
    if sites:
        first = sites[0]
        raw_code = first.get("code")
        raw_name = first.get("name")
        if raw_code:
            default_site_code = str(raw_code)
        if raw_name:
            default_site_name = str(raw_name)

    config: dict[str, Any] = {"subdomain": client.subdomain}
    if default_site_code:
        config["site_code"] = default_site_code

    display_name = default_site_name or client.subdomain
    return ConnectResult(
        external_account_id=f"{client.subdomain}:{default_site_code or 'default'}",
        external_account_name=display_name,
        config=config,
    )


def _build_client(context: IntegrationContext) -> RetailcrmClient:
    creds = context.credentials
    subdomain = creds.get("subdomain") or context.config.get("subdomain")
    api_key = creds.get("api_key")
    if not subdomain or not api_key:
        raise IntegrationConfigError("retailCRM connection is missing subdomain or api_key")
    return RetailcrmClient(subdomain=str(subdomain), api_key=str(api_key))


def _phone_field(phone: str) -> list[dict[str, str]]:
    return [{"number": phone}]


async def _run_create_order(client: RetailcrmClient, context: IntegrationContext, args: dict[str, Any]) -> str:
    first_name = (args.get("first_name") or "").strip()
    phone = (args.get("phone") or "").strip()
    if not first_name or not phone:
        raise IntegrationConfigError("first_name and phone are required to create an order")

    order: dict[str, Any] = {
        "firstName": first_name,
        "phone": phone,
        "customer": {
            "firstName": first_name,
            "phones": _phone_field(phone),
        },
    }
    if last_name := (args.get("last_name") or "").strip():
        order["lastName"] = last_name
        order["customer"]["lastName"] = last_name
    if email := (args.get("email") or "").strip():
        order["email"] = email
        order["customer"]["email"] = email
    if comment := (args.get("comment") or "").strip():
        order["customerComment"] = comment

    site = context.config.get("site_code")
    order_id = await client.create_order(order, site=str(site) if site else None)
    return f"Заказ создан в retailCRM. Номер: {order_id}."


async def _run_find_customer(client: RetailcrmClient, context: IntegrationContext, args: dict[str, Any]) -> str:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")

    customer = await client.find_customer_by_phone(phone)
    if customer is None:
        return f"Клиент с номером {phone} не найден в retailCRM."

    name_bits = [
        str(customer.get("firstName") or "").strip(),
        str(customer.get("lastName") or "").strip(),
    ]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    customer_id = customer.get("id")
    return f"Найден клиент: {full_name} (id={customer_id})."


async def _run_log_call_note(client: RetailcrmClient, context: IntegrationContext, args: dict[str, Any]) -> str:
    subject = (args.get("subject") or "").strip()
    description = (args.get("description") or "").strip()
    if not subject or not description:
        raise IntegrationConfigError("subject and description are required")

    task: dict[str, Any] = {
        "text": f"{subject}\n\n{description}",
        "commentary": description,
    }

    phone = (args.get("phone") or "").strip()
    if phone:
        try:
            customer = await client.find_customer_by_phone(phone)
        except IntegrationNotFoundError:
            customer = None
        if customer and customer.get("id"):
            task["customer"] = {"id": customer["id"]}

    task_id = await client.create_customer_task(task)
    return f"Заметка о звонке записана в retailCRM. id={task_id}."


_TOOL_HANDLERS = {
    CREATE_ORDER.name: _run_create_order,
    FIND_CUSTOMER.name: _run_find_customer,
    LOG_CALL_NOTE.name: _run_log_call_note,
}


async def execute_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown retailCRM tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, context, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.RETAILCRM,
    name_i18n_key="integrations_retailcrm_name",
    description_i18n_key="integrations_retailcrm_description",
    auth_method=AUTH_METHOD,
    tool_prefix=RETAILCRM_TOOL_PREFIX,
    tools=RETAILCRM_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
