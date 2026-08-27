import logging
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
    IntegrationOutcome,
    IntegrationTransientError,
    ProviderSpec,
)
from src.integrations.retailcrm.client import RetailcrmClient, normalise_phone
from src.integrations.retailcrm.tools import (
    CREATE_ORDER,
    FIND_CUSTOMER,
    LOG_CALL_NOTE,
    ORDER_STATUS,
    RETAILCRM_TOOL_PREFIX,
    RETAILCRM_TOOLS,
)

logger = logging.getLogger(__name__)

ORDER_CREATED_MESSAGE = "Заказ создан. Скажи собеседнику, что заказ оформлен; номер и систему не называй."
REQUIRED_SCOPES = ("customer_read", "order_read", "order_write", "task_write")
SITES_SCOPE = "reference_read"
USERS_SCOPE = "user_read"
TASK_TEXT_MAX = 255
TASK_COMMENTARY_MAX = 10000
TASK_PHONE_MAX = 50


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="subdomain",
            label_i18n_key="integrations_retailcrm_field_subdomain",
            kind=IntegrationAuthFieldKindEnum.TEXT,
            placeholder="acme",
            help_i18n_key="integrations_retailcrm_field_subdomain_help",
        ),
        AuthField(
            key="api_key",
            label_i18n_key="integrations_retailcrm_field_api_key",
            kind=IntegrationAuthFieldKindEnum.SECRET,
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

    if creds.get("success") is False:
        raise IntegrationAuthError(f"retailCRM rejected credentials: {creds.get('errorMsg') or 'unknown error'}")

    scopes = {str(scope) for scope in creds.get("scopes") or [] if scope}
    _require_scopes(scopes)

    sites = await _list_sites(client, scopes)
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

    performer_id = await _resolve_performer_id(client, scopes)

    config: dict[str, Any] = {"subdomain": client.subdomain}
    if default_site_code:
        config["site_code"] = default_site_code
    if performer_id is not None:
        config["performer_id"] = performer_id
    if SITES_SCOPE in scopes or not scopes:
        try:
            config["status_names"] = await client.list_status_names()
        except (IntegrationAuthError, IntegrationNotFoundError) as e:
            logger.warning(f"retailcrm_status_dictionary_unavailable: {e}")

    display_name = default_site_name or client.subdomain
    return ConnectResult(
        external_account_id=f"{client.subdomain}:{default_site_code or 'default'}",
        external_account_name=display_name,
        config=config,
    )


def _require_scopes(scopes: set[str]) -> None:
    if not scopes:
        return
    missing = [scope for scope in REQUIRED_SCOPES if scope not in scopes]
    if missing:
        raise IntegrationAuthError(f"retailCRM API key is missing required permissions: {', '.join(missing)}")


async def _list_sites(client: RetailcrmClient, scopes: set[str]) -> list[dict[str, Any]]:
    if scopes and SITES_SCOPE not in scopes:
        return []
    try:
        return await client.list_sites()
    except IntegrationAuthError, IntegrationNotFoundError:
        return []


async def _resolve_performer_id(client: RetailcrmClient, scopes: set[str]) -> int | None:
    if scopes and USERS_SCOPE not in scopes:
        return None
    try:
        users = await client.list_manager_users()
    except IntegrationAuthError, IntegrationNotFoundError:
        return None
    for user in users:
        performer_id = _positive_int(user.get("id"))
        if performer_id is not None:
            return performer_id
    return None


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        number = int(str(value).strip()) if isinstance(value, str) else int(value)
    except TypeError, ValueError:
        return None
    return number if number > 0 else None


def _build_client(context: IntegrationContext) -> RetailcrmClient:
    creds = context.credentials
    subdomain = creds.get("subdomain") or context.config.get("subdomain")
    api_key = creds.get("api_key")
    if not subdomain or not api_key:
        raise IntegrationConfigError("retailCRM connection is missing subdomain or api_key")
    return RetailcrmClient(subdomain=str(subdomain), api_key=str(api_key))


async def _run_create_order(
    client: RetailcrmClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    first_name = (args.get("first_name") or "").strip()
    phone = (args.get("phone") or "").strip()
    if not first_name or not phone:
        raise IntegrationConfigError("first_name and phone are required to create an order")

    order: dict[str, Any] = {"firstName": first_name, "phone": phone}
    if last_name := (args.get("last_name") or "").strip():
        order["lastName"] = last_name
    if email := (args.get("email") or "").strip():
        order["email"] = email
    if comment := (args.get("comment") or "").strip():
        order["customerComment"] = comment

    raw_customer_id = args.get("customer_id")
    if raw_customer_id is not None and raw_customer_id != "":
        customer_id = _positive_int(raw_customer_id)
        if customer_id is None:
            raise IntegrationConfigError(f"customer_id must be a retailCRM customer id, got {raw_customer_id!r}")
        order["customer"] = {"id": customer_id}

    site = context.config.get("site_code")
    order_id = await client.create_order(order, site=str(site) if site else None)
    return IntegrationOutcome.written(ORDER_CREATED_MESSAGE, str(order_id))


async def _run_find_customer(
    client: RetailcrmClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")

    customer = await client.find_customer_by_phone(phone)
    if customer is None:
        return IntegrationOutcome.read(f"Клиент с номером {phone} не найден.")

    name_bits = [
        str(customer.get("firstName") or "").strip(),
        str(customer.get("lastName") or "").strip(),
    ]
    full_name = " ".join(p for p in name_bits if p) or "(без имени)"
    customer_id = customer.get("id")
    return IntegrationOutcome.read(f"Найден клиент: {full_name} (id={customer_id}).")


async def _run_log_call_note(
    client: RetailcrmClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    subject = (args.get("subject") or "").strip()
    description = (args.get("description") or "").strip()
    if not subject or not description:
        raise IntegrationConfigError("subject and description are required")

    # text is maxLength 255, commentary is maxLength 10000 — a call summary only fits in the latter.
    task: dict[str, Any] = {
        "text": subject[:TASK_TEXT_MAX],
        "commentary": description[:TASK_COMMENTARY_MAX],
    }
    performer_id = _positive_int(context.config.get("performer_id"))
    if performer_id is not None:
        task["performerId"] = performer_id

    phone = (args.get("phone") or "").strip()
    if phone:
        task["phone"] = phone[:TASK_PHONE_MAX]
        customer = await _find_customer_for_task(client, phone)
        if customer is not None:
            customer_id = _positive_int(customer.get("id"))
            if customer_id is not None:
                task["customer"] = {"id": customer_id}

    task_id = await client.create_customer_task(task)
    return IntegrationOutcome.written(
        "Заметка о звонке записана. Скажи собеседнику, что всё зафиксировано; систему не называй.",
        str(task_id),
    )


async def _find_customer_for_task(client: RetailcrmClient, phone: str) -> dict[str, Any] | None:
    try:
        return await client.find_customer_by_phone(phone)
    except (IntegrationNotFoundError, IntegrationConfigError, IntegrationTransientError) as e:
        logger.warning(f"retailcrm_task_customer_lookup_failed: {e}")
        return None


def _describe_order(order: dict[str, Any], status_names: dict[str, str]) -> str:
    number = order.get("number") or order.get("id")
    code = str(order.get("status") or "")
    status = status_names.get(code) or code or "статус не указан"
    parts = [f"Заказ {number}: {status}"]
    delivery = order.get("delivery") or {}
    if isinstance(delivery, dict) and delivery.get("date"):
        parts.append(f"доставка {str(delivery['date'])[:10]}")
    if total := order.get("totalSumm"):
        parts.append(f"на сумму {total}")
    return ", ".join(parts)


async def _run_order_status(
    client: RetailcrmClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    number = (args.get("order_number") or "").strip()
    phone = (args.get("phone") or "").strip()
    status_names = context.config.get("status_names")
    status_names = status_names if isinstance(status_names, dict) else {}

    if number:
        orders = await client.list_orders({"filter[numbers][]": number})
        if phone:
            orders = [o for o in orders if _order_belongs_to(o, phone)]
        if not orders:
            return IntegrationOutcome.read(f"Заказ {number} не найден. Уточните номер, пожалуйста.")
        return IntegrationOutcome.read(_describe_order(orders[0], status_names))

    if not phone:
        raise IntegrationConfigError("order_number or phone is required")

    customer = await client.find_customer_by_phone(phone)
    if customer is None or not customer.get("id"):
        return IntegrationOutcome.read(f"Заказов по номеру {phone} не нашлось.")
    orders = await client.list_orders({"filter[customerId]": customer["id"]})
    if not orders:
        return IntegrationOutcome.read(f"Заказов по номеру {phone} не нашлось.")
    recent = sorted(orders, key=lambda o: str(o.get("createdAt") or ""), reverse=True)[:3]
    return IntegrationOutcome.read("\n".join(_describe_order(o, status_names) for o in recent))


def _order_belongs_to(order: dict[str, Any], phone: str) -> bool:
    needle = normalise_phone(phone)
    candidates = [order.get("phone"), (order.get("customer") or {}).get("phone")]
    for raw in candidates:
        stored = normalise_phone(str(raw or ""))
        if stored and needle and stored[-10:] == needle[-10:]:
            return True
    return False


TOOL_HANDLERS = {
    CREATE_ORDER.name: _run_create_order,
    FIND_CUSTOMER.name: _run_find_customer,
    LOG_CALL_NOTE.name: _run_log_call_note,
    ORDER_STATUS.name: _run_order_status,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
    handler = TOOL_HANDLERS.get(tool_name)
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
    ready=False,
)
