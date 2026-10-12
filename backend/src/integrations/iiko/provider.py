import re
from datetime import datetime, timedelta
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationOutcome,
    ProviderSpec,
    positive_vendor_id,
)
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.iiko.tools import (
    CREATE_GUEST,
    FIND_CUSTOMER,
    FIND_FREE_TABLES,
    IIKO_TOOL_PREFIX,
    IIKO_TOOLS,
    RESERVE_MINUTES,
)

WORKLOAD_START = "1970-01-01 00:00:00.000"
WORKLOAD_MAX_RESERVES = 500

PROBE_PHONE = "+70000000000"
GUESTS_INFO_GROUP_HINT = (
    "У ключа iiko нет группы прав «Guests: info» — она нужна обоим инструментам по гостям. "
    "Включите её для этого ключа в iikoWeb (Интеграции → API-ключи) и подключите интеграцию заново."
)

AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="api_key",
            label_i18n_key="integrations_iiko_field_api_key",
            kind=IntegrationAuthFieldKindEnum.SECRET,
        ),
        AuthField(key="app_id", label_i18n_key="integrations_iiko_field_app_id"),
        AuthField(
            key="client_secret",
            label_i18n_key="integrations_iiko_field_client_secret",
            kind=IntegrationAuthFieldKindEnum.SECRET,
        ),
        AuthField(key="organization_id", label_i18n_key="integrations_iiko_field_organization_id", required=False),
    ),
)


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    client = _client_from_credentials(credentials)
    organizations = await client.list_organizations()
    if not organizations:
        raise IntegrationAuthError("iiko authenticated but no organisations were returned")

    requested = str(credentials.get("organization_id") or "").strip()
    if requested:
        organizations = [organization for organization in organizations if organization.get("id") == requested]
    if len(organizations) != 1:
        raise IntegrationConfigError("Select one permitted iiko organization using organization_id")
    first = organizations[0]
    organization_id = str(first.get("id") or "").strip()
    if not organization_id:
        raise IntegrationConfigError("iiko /organizations response missing id")
    organization_name = str(first.get("name") or organization_id)
    await _probe_guests_info(client, organization_id)

    config: dict[str, Any] = {"organization_id": organization_id, "organization_name": organization_name}
    terminal_group_ids = await client.list_terminal_groups(organization_id)
    if not terminal_group_ids:
        raise IntegrationConfigError("iiko free-table lookup requires accessible terminal groups")
    sections = await client.list_restaurant_sections(terminal_group_ids)
    if not sections:
        raise IntegrationConfigError("iiko free-table lookup requires accessible restaurant sections")
    config["terminal_group_ids"] = terminal_group_ids
    config["restaurant_sections"] = sections

    return ConnectResult(external_account_id=organization_id, external_account_name=organization_name, config=config)


async def _probe_guests_info(client: IikoCloudClient, organization_id: str) -> None:
    try:
        await client.find_customer_by_phone(organization_id, PROBE_PHONE)
    except IntegrationAuthError as e:
        raise IntegrationAuthError(GUESTS_INFO_GROUP_HINT) from e


def _build_client(context: IntegrationContext) -> IikoCloudClient:
    return _client_from_credentials(context.credentials)


def _client_from_credentials(credentials: dict[str, Any]) -> IikoCloudClient:
    return IikoCloudClient(
        api_key=str(credentials.get("api_key") or ""),
        app_id=str(credentials.get("app_id") or ""),
        client_secret=str(credentials.get("client_secret") or ""),
    )


def _organization_id(context: IntegrationContext) -> str:
    organization_id = context.config.get("organization_id")
    if not organization_id:
        raise IntegrationConfigError("iiko connection is missing organization_id")
    return str(organization_id)


def _normalise_phone(phone: str) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D+", "", phone)
    if not digits:
        return ""
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return f"+{digits}"


def _phone_lookup_variants(phone: str) -> list[str]:
    canonical = _normalise_phone(phone)
    if not canonical:
        return []
    digits = canonical.lstrip("+")
    variants = [canonical, digits]
    if len(digits) == 11 and digits.startswith("7"):
        variants.append("8" + digits[1:])
    seen: set[str] = set()
    return [v for v in variants if not (v in seen or seen.add(v))]


async def _lookup_customer(client: IikoCloudClient, organization_id: str, phone: str) -> dict[str, Any] | None:
    answered = False
    last_error: IntegrationConfigError | None = None
    for variant in _phone_lookup_variants(phone):
        try:
            customer = await client.find_customer_by_phone(organization_id, variant)
        except IntegrationConfigError as e:
            last_error = e
            continue
        answered = True
        if customer is not None:
            return customer
    if not answered and last_error is not None:
        raise last_error
    return None


async def _run_find_customer(
    client: IikoCloudClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    raw_phone = (args.get("phone") or "").strip()
    canonical = _normalise_phone(raw_phone)
    if not canonical:
        raise IntegrationConfigError("phone is required")

    customer = await _lookup_customer(client, _organization_id(context), raw_phone)
    if customer is None:
        return IntegrationOutcome.read(f"Гость с номером {canonical} не найден.")

    name_bits = [str(customer.get("name") or "").strip(), str(customer.get("surname") or "").strip()]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    return IntegrationOutcome.read(f"Найден гость: {full_name} (id={customer.get('id')}).")


async def _run_create_guest(
    client: IikoCloudClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    first_name = (args.get("first_name") or "").strip()
    phone = _normalise_phone(args.get("phone") or "")
    if not first_name or not phone:
        raise IntegrationConfigError("first_name and phone are required to create a guest")

    last_name = (args.get("last_name") or "").strip() or None
    organization_id = _organization_id(context)
    existing = await _lookup_customer(client, organization_id, phone)

    existing_name = str((existing or {}).get("name") or "").strip()
    existing_surname = str((existing or {}).get("surname") or "").strip()
    name = None if existing_name else first_name
    surname = None if existing_surname else last_name
    if existing is not None and name is None and surname is None:
        return IntegrationOutcome.declined(
            "Гость уже есть, менять нечего. Скажи собеседнику, что данные уже записаны; систему не называй."
        )

    customer_id = await client.create_or_update_customer(
        organization_id,
        phone=phone,
        name=name,
        surname=surname,
        is_new_guest=existing is None,
        customer_id=str((existing or {}).get("id") or "") or None,
    )
    return IntegrationOutcome.written(
        "Гость сохранён. Скажи собеседнику, что данные записаны; номер и систему не называй.",
        str(customer_id),
    )


def _iiko_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as e:
        raise IntegrationConfigError(f"Invalid datetime: {value!r}") from e
    if parsed.tzinfo is not None:
        raise IntegrationConfigError("iiko booking time must be local to the selected terminal")
    return parsed.strftime("%Y-%m-%d %H:%M:%S.000")


def _sections(context: IntegrationContext) -> list[dict[str, Any]]:
    sections = context.config.get("restaurant_sections")
    if not isinstance(sections, list) or not sections:
        raise IntegrationConfigError("iiko connection has no restaurant sections recorded — reconnect the integration.")
    return [s for s in sections if isinstance(s, dict)]


def _free_table_ids(sections: list[dict[str, Any]], busy: set[str], guests: int) -> list[tuple[str, str, int]]:
    free: list[tuple[str, str, int]] = []
    for section in sections:
        for table in section.get("tables") or []:
            if not isinstance(table, dict) or table.get("isDeleted"):
                continue
            table_id = str(table.get("id") or "")
            capacity = int(table.get("seatingCapacity") or 0)
            if not table_id or table_id in busy or capacity < guests:
                continue
            label = str(table.get("name") or table.get("number") or table_id)
            free.append((table_id, f"{label} ({section.get('name')})", capacity))
    return sorted(free, key=lambda t: t[2])


async def _run_find_free_tables(
    client: IikoCloudClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    when = (args.get("datetime") or "").strip()
    guests = args.get("guests")
    if not when or guests is None:
        raise IntegrationConfigError("datetime and guests are required")
    guests = positive_vendor_id(guests)
    if guests is None:
        raise IntegrationConfigError("guests must be a positive integer")

    sections = _sections(context)
    start = _iiko_time(when)
    end = _iiko_time((datetime.fromisoformat(when.replace("Z", "")) + timedelta(minutes=RESERVE_MINUTES)).isoformat())
    reserves = await client.sections_workload([str(s["id"]) for s in sections if s.get("id")], WORKLOAD_START, end)
    if len(reserves) > WORKLOAD_MAX_RESERVES:
        raise IntegrationConfigError("iiko workload exceeds the supported lookup size")
    busy: set[str] = set()
    for reserve in reserves:
        try:
            reserve_start = datetime.fromisoformat(reserve["estimatedStartTime"])
            duration = positive_vendor_id(reserve.get("durationInMinutes"))
            if duration is None:
                raise ValueError("invalid duration")
            reserve_end = reserve_start + timedelta(minutes=duration)
            if reserve_start < datetime.fromisoformat(end) and reserve_end > datetime.fromisoformat(start):
                busy.update(str(tid) for tid in reserve["tableIds"])
        except (KeyError, TypeError, ValueError, OverflowError) as e:
            raise IntegrationConfigError("iiko workload does not provide usable reservation intervals") from e
    free = _free_table_ids(sections, busy, guests)
    period = f"с {start[:16]} до {end[:16]} ({RESERVE_MINUTES} минут)"
    if not free:
        return IntegrationOutcome.read(f"Свободных столиков на {guests} чел. {period} нет.")
    listed = ", ".join(f"{label} — id {table_id}" for table_id, label, _ in free[:5])
    return IntegrationOutcome.read(f"Свободные столики {period}: {listed}")


TOOL_HANDLERS = {
    FIND_CUSTOMER.name: _run_find_customer,
    CREATE_GUEST.name: _run_create_guest,
    FIND_FREE_TABLES.name: _run_find_free_tables,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
    handler = TOOL_HANDLERS.get(tool_name)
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
    ready=False,
)
