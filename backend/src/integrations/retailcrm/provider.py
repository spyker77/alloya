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
from src.integrations.retailcrm.client import RetailcrmClient, customer_phone_digits, normalise_phone, phones_match
from src.integrations.retailcrm.tools import (
    CREATE_ORDER,
    FIND_CUSTOMER,
    LOG_CALL_NOTE,
    ORDER_STATUS,
    RETAILCRM_TOOL_PREFIX,
    RETAILCRM_TOOLS,
)

logger = logging.getLogger(__name__)

ORDER_CREATED_MESSAGE = "Заявка на заказ создана. Состав, оплату и доставку должен подтвердить сотрудник"
REQUIRED_SCOPES = ("customer_read", "order_read", "order_write", "task_write", "reference_read", "user_read")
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
        AuthField(key="site_code", label_i18n_key="integrations_retailcrm_field_site_code", required=False),
        AuthField(key="performer_id", label_i18n_key="integrations_retailcrm_field_performer_id", required=False),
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

    sites = [site for site in await client.list_sites() if site.get("active", True)]
    if creds.get("siteAccess") not in ("access_full", "access_selective"):
        raise IntegrationConfigError("retailCRM key does not identify its shop access mode")
    if creds.get("siteAccess") == "access_selective":
        permitted = creds.get("sitesAvailable")
        if not isinstance(permitted, list):
            raise IntegrationConfigError("retailCRM key does not identify its permitted shops")
        sites = [site for site in sites if site.get("code") in permitted]
    requested_site = str(credentials.get("site_code") or "").strip()
    if requested_site:
        sites = [site for site in sites if site.get("code") == requested_site]
    if len(sites) != 1 or not sites[0].get("code"):
        raise IntegrationConfigError("Select one permitted retailCRM shop using site_code")
    default_site_code = str(sites[0]["code"])
    default_site_name = str(sites[0].get("name") or default_site_code)

    users = [
        user
        for user in await client.list_manager_users()
        if user.get("active") is True and user.get("isManager") is True
    ]
    requested_performer = credentials.get("performer_id")
    if requested_performer is not None and requested_performer != "":
        selected_id = _positive_int(requested_performer)
        if selected_id is None:
            raise IntegrationConfigError("performer_id must identify a retailCRM manager")
        users = [user for user in users if _positive_int(user.get("id")) == selected_id]
    if len(users) != 1 or (performer_id := _positive_int(users[0].get("id"))) is None:
        raise IntegrationConfigError("Select one active retailCRM manager using performer_id")

    config: dict[str, Any] = {
        "subdomain": client.subdomain,
        "site_code": default_site_code,
        "performer_id": performer_id,
    }
    config["status_names"] = await client.list_status_names()

    display_name = default_site_name or client.subdomain
    return ConnectResult(
        external_account_id=f"{client.subdomain}:{default_site_code}",
        external_account_name=display_name,
        config=config,
    )


def _require_scopes(scopes: set[str]) -> None:
    missing = [scope for scope in REQUIRED_SCOPES if scope not in scopes]
    if missing:
        raise IntegrationAuthError(f"retailCRM API key is missing required permissions: {', '.join(missing)}")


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


def _site_code(context: IntegrationContext) -> str:
    site = context.config.get("site_code")
    if not isinstance(site, str) or not site.strip():
        raise IntegrationConfigError("Select a retailCRM shop before using this connection")
    return site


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

    order_id = await client.create_order(order, site=_site_code(context))
    return IntegrationOutcome.written(ORDER_CREATED_MESSAGE, str(order_id))


async def _run_find_customer(
    client: RetailcrmClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")

    customer = await client.find_customer_by_phone(phone, _site_code(context))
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

    task: dict[str, Any] = {
        "text": subject[:TASK_TEXT_MAX],
        "commentary": description[:TASK_COMMENTARY_MAX],
    }
    performer_id = _positive_int(context.config.get("performer_id"))
    if performer_id is None:
        raise IntegrationConfigError("Select a retailCRM task assignee before creating tasks")
    task["performerId"] = performer_id

    phone = (args.get("phone") or "").strip()
    if phone:
        task["phone"] = phone[:TASK_PHONE_MAX]
        customer = await _find_customer_for_task(client, phone, _site_code(context))
        if customer is not None:
            customer_id = _positive_int(customer.get("id"))
            if customer_id is not None:
                task["customer"] = {"id": customer_id}

    task_id = await client.create_customer_task(task)
    return IntegrationOutcome.written(
        "Заметка о звонке записана. Скажи собеседнику, что всё зафиксировано; систему не называй.",
        str(task_id),
    )


async def _find_customer_for_task(client: RetailcrmClient, phone: str, site: str) -> dict[str, Any] | None:
    try:
        return await client.find_customer_by_phone(phone, site)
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
        orders = await client.list_orders({"filter[numbers][]": number, "filter[sites][]": _site_code(context)})
        if phone:
            orders = [o for o in orders if _order_belongs_to(o, phone)]
        if not orders:
            return IntegrationOutcome.read(f"Заказ {number} не найден. Уточните номер, пожалуйста.")
        return IntegrationOutcome.read(_describe_order(orders[0], status_names))

    if not phone:
        raise IntegrationConfigError("order_number or phone is required")

    customer = await client.find_customer_by_phone(phone, _site_code(context))
    if customer is None or not customer.get("id"):
        return IntegrationOutcome.read(f"Заказов по номеру {phone} не нашлось.")
    orders = await client.list_orders({"filter[customerId]": customer["id"], "filter[sites][]": _site_code(context)})
    if not orders:
        return IntegrationOutcome.read(f"Заказов по номеру {phone} не нашлось.")
    recent = sorted(orders, key=lambda o: str(o.get("createdAt") or ""), reverse=True)[:3]
    return IntegrationOutcome.read("\n".join(_describe_order(o, status_names) for o in recent))


def _order_belongs_to(order: dict[str, Any], phone: str) -> bool:
    needle = normalise_phone(phone)
    customer = order.get("customer")
    candidates = [normalise_phone(str(order.get("phone") or ""))]
    if isinstance(customer, dict):
        candidates.extend(customer_phone_digits(customer))
    return any(phones_match(stored, needle) for stored in candidates)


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
