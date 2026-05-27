import logging
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
    ProviderSpec,
)
from src.integrations.bitrix24.client import Bitrix24Client, Bitrix24WebhookCredentials
from src.integrations.bitrix24.tools import (
    BITRIX24_TOOL_PREFIX,
    BITRIX24_TOOLS,
    CREATE_LEAD,
    FIND_CONTACT,
    LOG_CALL_NOTE,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.WEBHOOK_URL,
    fields=(
        AuthField(
            key="webhook_url",
            label_i18n_key="integrations_bitrix24_field_webhook_url",
            kind=IntegrationAuthFieldKindEnum.SECRET,
            placeholder="https://acme.bitrix24.ru/rest/12/abcdef0123456789/",
            help_i18n_key="integrations_bitrix24_field_webhook_url_help",
        ),
    ),
)


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    raw_url = str(credentials.get("webhook_url") or "").strip()
    if not raw_url:
        raise IntegrationConfigError("webhook_url is required")

    parsed = Bitrix24WebhookCredentials.parse(raw_url)
    client = Bitrix24Client(raw_url)
    user = await client.get_current_user()

    name_bits = [str(user.get("NAME") or "").strip(), str(user.get("LAST_NAME") or "").strip()]
    display_name = " ".join(p for p in name_bits if p) or parsed.portal

    config: dict[str, Any] = {
        "portal": parsed.portal,
        "user_id": parsed.user_id,
    }
    timezone = user.get("TIME_ZONE") or user.get("TIME_ZONE_OFFSET")
    if timezone:
        config["timezone"] = str(timezone)

    return ConnectResult(
        external_account_id=f"{parsed.portal}:{parsed.user_id}",
        external_account_name=f"{display_name} · {parsed.portal}",
        config=config,
    )


def _build_client(context: IntegrationContext) -> Bitrix24Client:
    webhook_url = context.credentials.get("webhook_url")
    if not webhook_url:
        raise IntegrationConfigError("Bitrix24 connection is missing the webhook URL")
    return Bitrix24Client(str(webhook_url))


def _format_phones_field(phone: str) -> list[dict[str, str]]:
    return [{"VALUE": phone, "VALUE_TYPE": "WORK"}]


async def _run_create_lead(client: Bitrix24Client, args: dict[str, Any]) -> str:
    title = (args.get("title") or "").strip()
    name = (args.get("name") or "").strip()
    phone = (args.get("phone") or "").strip()
    if not title or not name or not phone:
        raise IntegrationConfigError("title, name and phone are required to create a lead")

    fields: dict[str, Any] = {
        "TITLE": title,
        "NAME": name,
        "PHONE": _format_phones_field(phone),
        "SOURCE_ID": "CALL",
    }
    if last_name := (args.get("last_name") or "").strip():
        fields["LAST_NAME"] = last_name
    if email := (args.get("email") or "").strip():
        fields["EMAIL"] = [{"VALUE": email, "VALUE_TYPE": "WORK"}]
    if comments := (args.get("comments") or "").strip():
        fields["COMMENTS"] = comments

    lead_id = await client.add_lead(fields)
    return f"Лид создан в Bitrix24. Номер: {lead_id}."


async def _run_find_contact(client: Bitrix24Client, args: dict[str, Any]) -> str:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")

    contact = await client.find_contact_by_phone(phone)
    if contact is None:
        return f"Контакт с номером {phone} не найден в Bitrix24."

    name_bits = [
        str(contact.get("NAME") or "").strip(),
        str(contact.get("LAST_NAME") or "").strip(),
    ]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    contact_id = contact.get("ID")
    return f"Найден контакт: {full_name} (id={contact_id})."


async def _run_log_call_note(client: Bitrix24Client, args: dict[str, Any]) -> str:
    subject = (args.get("subject") or "").strip()
    description = (args.get("description") or "").strip()
    if not subject or not description:
        raise IntegrationConfigError("subject and description are required")

    fields: dict[str, Any] = {
        "SUBJECT": subject,
        "DESCRIPTION": description,
        "DESCRIPTION_TYPE": 1,
        "TYPE_ID": 2,
        "DIRECTION": 2,
        "COMPLETED": "Y",
        "RESPONSIBLE_ID": None,
    }

    phone = (args.get("phone") or "").strip()
    if phone:
        try:
            contact = await client.find_contact_by_phone(phone)
        except IntegrationNotFoundError:
            contact = None
        if contact and contact.get("ID"):
            fields["OWNER_TYPE_ID"] = 3
            fields["OWNER_ID"] = contact["ID"]
        fields["COMMUNICATIONS"] = [
            {
                "VALUE": phone,
                "TYPE": "PHONE",
            }
        ]

    activity_id = await client.add_call_activity(fields)
    return f"Заметка о звонке записана в Bitrix24. id={activity_id}."


TOOL_HANDLERS = {
    CREATE_LEAD.name: _run_create_lead,
    FIND_CONTACT.name: _run_find_contact,
    LOG_CALL_NOTE.name: _run_log_call_note,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> str:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown Bitrix24 tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.BITRIX24,
    name_i18n_key="integrations_bitrix24_name",
    description_i18n_key="integrations_bitrix24_description",
    auth_method=AUTH_METHOD,
    tool_prefix=BITRIX24_TOOL_PREFIX,
    tools=BITRIX24_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
