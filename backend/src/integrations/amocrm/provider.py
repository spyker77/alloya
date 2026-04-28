import logging
from typing import Any

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.amocrm.client import AmocrmClient
from src.integrations.amocrm.tools import (
    AMOCRM_TOOL_PREFIX,
    AMOCRM_TOOLS,
    CREATE_LEAD,
    FIND_CONTACT,
)
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationConfigError,
    IntegrationContext,
    ProviderSpec,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.LONG_LIVED_TOKEN,
    fields=(
        AuthField(
            key="subdomain",
            label_i18n_key="integrations_amocrm_field_subdomain",
            kind="text",
            placeholder="acme",
            help_i18n_key="integrations_amocrm_field_subdomain_help",
        ),
        AuthField(
            key="access_token",
            label_i18n_key="integrations_amocrm_field_access_token",
            kind="secret",
            help_i18n_key="integrations_amocrm_field_access_token_help",
        ),
    ),
)


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    subdomain = str(credentials.get("subdomain") or "").strip()
    access_token = str(credentials.get("access_token") or "").strip()
    if not subdomain:
        raise IntegrationConfigError("subdomain is required")
    if not access_token:
        raise IntegrationConfigError("access_token is required")

    client = AmocrmClient(subdomain=subdomain, access_token=access_token)
    account = await client.get_account()

    # amoCRM's /account endpoint always returns an ``id`` — fail fast if it
    # doesn't so we surface the API-contract break instead of silently using
    # the subdomain as the external account identifier.
    if "id" not in account:
        raise IntegrationConfigError("amoCRM /account response is missing the required 'id' field")
    account_id = account["id"]
    name = str(account.get("name") or client.subdomain)
    config: dict[str, Any] = {"subdomain": client.subdomain}
    if currency := account.get("currency"):
        config["currency"] = currency
    if timezone := account.get("current_user_timezone") or account.get("timezone"):
        config["timezone"] = timezone

    return ConnectResult(
        external_account_id=str(account_id),
        external_account_name=name,
        config=config,
    )


def _build_client(context: IntegrationContext) -> AmocrmClient:
    creds = context.credentials
    subdomain = creds.get("subdomain") or context.config.get("subdomain")
    access_token = creds.get("access_token")
    if not subdomain or not access_token:
        raise IntegrationConfigError("amoCRM connection is missing subdomain or access_token")
    return AmocrmClient(subdomain=str(subdomain), access_token=str(access_token))


def _phone_custom_field(phone: str) -> dict[str, Any]:
    return {
        "field_code": "PHONE",
        "values": [{"value": phone, "enum_code": "WORK"}],
    }


async def _run_create_lead(client: AmocrmClient, args: dict[str, Any]) -> str:
    title = (args.get("title") or "").strip()
    name = (args.get("name") or "").strip()
    phone = (args.get("phone") or "").strip()
    if not title or not name or not phone:
        raise IntegrationConfigError("title, name and phone are required to create a lead")

    contact: dict[str, Any] = {
        "first_name": name,
        "custom_fields_values": [_phone_custom_field(phone)],
    }

    lead: dict[str, Any] = {
        "name": title,
        "_embedded": {"contacts": [contact]},
    }
    if (price := args.get("price")) is not None:
        try:
            lead["price"] = int(price)
        except (TypeError, ValueError) as exc:
            raise IntegrationConfigError("price must be an integer") from exc
    if comment := (args.get("comment") or "").strip():
        lead["name"] = f"{title} — {comment}"

    lead_id = await client.create_lead(lead)
    return f"Лид создан в amoCRM. Номер: {lead_id}."


async def _run_find_contact(client: AmocrmClient, args: dict[str, Any]) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        raise IntegrationConfigError("query is required")

    contact = await client.find_contact_by_query(query)
    if contact is None:
        return f"Контакт «{query}» не найден в amoCRM."

    contact_id = contact.get("id")
    name = str(contact.get("name") or "(без имени)")
    return f"Найден контакт: {name} (id={contact_id})."


_TOOL_HANDLERS = {
    CREATE_LEAD.name: _run_create_lead,
    FIND_CONTACT.name: _run_find_contact,
}


async def execute_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown amoCRM tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.AMOCRM,
    name_i18n_key="integrations_amocrm_name",
    description_i18n_key="integrations_amocrm_description",
    auth_method=AUTH_METHOD,
    tool_prefix=AMOCRM_TOOL_PREFIX,
    tools=AMOCRM_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
