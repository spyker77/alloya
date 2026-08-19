import logging
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.amocrm.client import AmocrmClient
from src.integrations.amocrm.tools import AMOCRM_TOOL_PREFIX, AMOCRM_TOOLS, CREATE_LEAD, FIND_CONTACT
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationOutcome,
    ProviderSpec,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.LONG_LIVED_TOKEN,
    fields=(
        AuthField(
            key="subdomain",
            label_i18n_key="integrations_amocrm_field_subdomain",
            kind=IntegrationAuthFieldKindEnum.TEXT,
            placeholder="acme",
            help_i18n_key="integrations_amocrm_field_subdomain_help",
        ),
        AuthField(
            key="access_token",
            label_i18n_key="integrations_amocrm_field_access_token",
            kind=IntegrationAuthFieldKindEnum.SECRET,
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
    return {"field_code": "PHONE", "values": [{"value": phone, "enum_code": "WORK"}]}


def _optional_contact_id(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise IntegrationConfigError("contact_id must be an amoCRM contact id (integer)") from e


async def _run_create_lead(client: AmocrmClient, args: dict[str, Any]) -> IntegrationOutcome:
    title = (args.get("title") or "").strip()
    name = (args.get("name") or "").strip()
    phone = (args.get("phone") or "").strip()
    contact_id = _optional_contact_id(args.get("contact_id"))
    if not title:
        raise IntegrationConfigError("title is required to create a lead")
    if contact_id is None and (not name or not phone):
        raise IntegrationConfigError("name and phone are required to create a lead for a new contact")

    # A caller we already looked up is LINKED by id; only an unknown caller gets a new inline contact model.
    if contact_id is None:
        contact: dict[str, Any] = {"first_name": name, "custom_fields_values": [_phone_custom_field(phone)]}
    else:
        contact = {"id": contact_id}

    lead: dict[str, Any] = {"name": title, "_embedded": {"contacts": [contact]}}
    if (price := args.get("price")) is not None:
        try:
            lead["price"] = int(price)
        except (TypeError, ValueError) as e:
            raise IntegrationConfigError("price must be an integer") from e
    if comment := (args.get("comment") or "").strip():
        lead["name"] = f"{title} — {comment}"

    lead_id, merged = await client.create_lead(lead)
    if merged:
        return IntegrationOutcome.written(
            "Заявка уже была — она обновлена. Скажи собеседнику, что всё записано; не называй системы и номера.",
            str(lead_id),
        )
    return IntegrationOutcome.written(
        "Заявка создана. Скажи собеседнику, что всё записано; номер и систему не называй.",
        str(lead_id),
    )


async def _run_find_contact(client: AmocrmClient, args: dict[str, Any]) -> IntegrationOutcome:
    query = (args.get("query") or "").strip()
    if not query:
        raise IntegrationConfigError("query is required")

    contact = await client.find_contact_by_query(query)
    if contact is None:
        return IntegrationOutcome.read(f"Контакт «{query}» не найден.")

    contact_id = contact.get("id")
    name = str(contact.get("name") or "(без имени)")
    return IntegrationOutcome.read(f"Найден контакт: {name} (id={contact_id}).")


TOOL_HANDLERS = {CREATE_LEAD.name: _run_create_lead, FIND_CONTACT.name: _run_find_contact}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
    handler = TOOL_HANDLERS.get(tool_name)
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
    ready=False,
)
