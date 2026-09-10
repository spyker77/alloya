import logging
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.enums.telephony import CallDirectionEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
    IntegrationOutcome,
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


CONNECT_REJECTED_HINT = (
    "Битрикс24 отклонил вебхук. Возможны две причины: адрес вебхука неверный или отозван, либо на портале "
    "нет доступа к REST API — он доступен только на платных тарифах Битрикс24 при активной подписке "
    "«Маркетплейс». Проверьте оба варианта и подключите интеграцию заново."
)

OWNER_TYPE_LEAD = 1
OWNER_TYPE_CONTACT = 3
ACTIVITY_TYPE_CALL = 2
ACTIVITY_DIRECTIONS = {CallDirectionEnum.INCOMING: 1, CallDirectionEnum.OUTGOING: 2}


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
    try:
        fields = await client.get_lead_fields()
    except IntegrationAuthError as e:
        raise IntegrationAuthError(CONNECT_REJECTED_HINT) from e

    supplied_fields = {"TITLE", "NAME", "PHONE", "SOURCE_ID", "LAST_NAME", "EMAIL", "COMMENTS"}
    unsupported = [
        name
        for name, field in fields.items()
        if isinstance(field, dict)
        and field.get("isRequired")
        and not field.get("isReadOnly")
        and name not in supplied_fields
    ]
    if unsupported:
        raise IntegrationConfigError("Bitrix24 leads require unsupported fields: " + ", ".join(unsupported))

    config: dict[str, Any] = {
        "portal": parsed.portal,
        "user_id": parsed.user_id,
        "responsible_user_id": parsed.user_id,
    }

    return ConnectResult(
        external_account_id=f"{parsed.portal}:{parsed.user_id}",
        external_account_name=parsed.portal,
        config=config,
    )


def _build_client(context: IntegrationContext) -> Bitrix24Client:
    webhook_url = context.credentials.get("webhook_url")
    if not webhook_url:
        raise IntegrationConfigError("Bitrix24 connection is missing the webhook URL")
    return Bitrix24Client(str(webhook_url))


def _format_phones_field(phone: str) -> list[dict[str, str]]:
    return [{"VALUE": phone, "VALUE_TYPE": "WORK"}]


async def _run_create_lead(
    client: Bitrix24Client,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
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
    return IntegrationOutcome.written(
        "Заявка создана. Скажи собеседнику, что всё записано; номер и систему не называй.",
        str(lead_id),
    )


async def _run_find_contact(
    client: Bitrix24Client,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")

    contact = await client.find_contact_by_phone(phone)
    if contact is None:
        return IntegrationOutcome.read(f"Контакт с номером {phone} не найден.")

    name_bits = [
        str(contact.get("NAME") or "").strip(),
        str(contact.get("LAST_NAME") or "").strip(),
    ]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    contact_id = contact.get("ID")
    return IntegrationOutcome.read(f"Найден контакт: {full_name} (id={contact_id}).")


def _crm_id(value: Any, what: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise IntegrationConfigError(f"Bitrix24 returned a non-numeric {what}: {value!r}") from e


def _responsible_user_id(client: Bitrix24Client, context: IntegrationContext) -> int:
    stored = context.config.get("responsible_user_id")
    return _crm_id(stored if stored is not None else client.user_id, "responsible user id")


async def _resolve_activity_owner(client: Bitrix24Client, phone: str) -> tuple[int, int] | None:
    try:
        duplicates = await client.find_duplicates_by_phone(phone)
    except IntegrationNotFoundError:
        return None
    for owner_type_id, key in ((OWNER_TYPE_CONTACT, "CONTACT"), (OWNER_TYPE_LEAD, "LEAD")):
        found = duplicates.get(key) or []
        if found:
            return owner_type_id, _crm_id(found[0], f"{key.lower()} id")
    return None


async def _run_log_call_note(
    client: Bitrix24Client,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    subject = (args.get("subject") or "").strip()
    description = (args.get("description") or "").strip()
    phone = (args.get("phone") or "").strip()
    if not subject or not description or not phone:
        raise IntegrationConfigError("subject, description and phone are required")
    if context.direction is None:
        raise IntegrationConfigError("Call direction is required to record a Bitrix24 call activity")

    owner = await _resolve_activity_owner(client, phone)
    if owner is None:
        return IntegrationOutcome.declined(
            f"Нет ни контакта, ни лида с номером {phone}, а заметку нужно к чему-то привязать. "
            "Сначала создай лид через bitrix24_create_lead, потом запиши заметку."
        )
    owner_type_id, owner_id = owner

    fields: dict[str, Any] = {
        "SUBJECT": subject,
        "DESCRIPTION": description,
        "DESCRIPTION_TYPE": 1,
        "TYPE_ID": ACTIVITY_TYPE_CALL,
        "DIRECTION": ACTIVITY_DIRECTIONS[context.direction],
        "COMPLETED": "Y",
        "RESPONSIBLE_ID": _responsible_user_id(client, context),
        "OWNER_TYPE_ID": owner_type_id,
        "OWNER_ID": owner_id,
        "COMMUNICATIONS": [{"VALUE": phone, "ENTITY_ID": owner_id, "ENTITY_TYPE_ID": owner_type_id}],
    }

    activity_id = await client.add_call_activity(fields)
    return IntegrationOutcome.written(
        "Заметка о звонке записана. Скажи собеседнику, что всё зафиксировано; номер и систему не называй.",
        str(activity_id),
    )


TOOL_HANDLERS = {
    CREATE_LEAD.name: _run_create_lead,
    FIND_CONTACT.name: _run_find_contact,
    LOG_CALL_NOTE.name: _run_log_call_note,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown Bitrix24 tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, context, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.BITRIX24,
    name_i18n_key="integrations_bitrix24_name",
    description_i18n_key="integrations_bitrix24_description",
    auth_method=AUTH_METHOD,
    tool_prefix=BITRIX24_TOOL_PREFIX,
    tools=BITRIX24_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
    ready=False,
)
