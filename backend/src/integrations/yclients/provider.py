import logging
from typing import Any

from src.config import CONFIG
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationConfigError,
    IntegrationContext,
    ProviderSpec,
)
from src.integrations.yclients.client import YclientsClient
from src.integrations.yclients.tools import (
    BOOK_APPOINTMENT,
    FIND_AVAILABLE_SLOTS,
    SEARCH_SERVICES,
    YCLIENTS_TOOL_PREFIX,
    YCLIENTS_TOOLS,
)

logger = logging.getLogger(__name__)


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="company_id",
            label_i18n_key="integrations_yclients_field_company_id",
            kind="text",
            placeholder="123456",
            help_i18n_key="integrations_yclients_field_company_id_help",
        ),
        AuthField(
            key="user_token",
            label_i18n_key="integrations_yclients_field_user_token",
            kind="secret",
            help_i18n_key="integrations_yclients_field_user_token_help",
        ),
    ),
)


def _coerce_company_id(raw: Any) -> int:
    if isinstance(raw, int):
        return raw
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise IntegrationConfigError("company_id must be a positive integer") from exc


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    company_id = _coerce_company_id(credentials.get("company_id"))
    user_token = str(credentials.get("user_token") or "").strip()
    if not user_token:
        raise IntegrationConfigError("user_token is required")

    client = YclientsClient(
        user_token=user_token,
        partner_token=CONFIG.YCLIENTS_PARTNER_TOKEN or None,
    )
    company = await client.get_company(company_id)
    title = str(company.get("title") or company.get("short_descr") or f"Company {company_id}")
    timezone = company.get("timezone_name") or company.get("timezone") or None
    config: dict[str, Any] = {"company_id": company_id}
    if timezone:
        config["timezone"] = timezone
    return ConnectResult(
        external_account_id=str(company_id),
        external_account_name=title,
        config=config,
    )


def _build_client(context: IntegrationContext) -> YclientsClient:
    creds = context.credentials
    company_id = context.config.get("company_id")
    if company_id is None:
        company_id = _coerce_company_id(creds.get("company_id"))
    return YclientsClient(
        user_token=str(creds["user_token"]),
        partner_token=CONFIG.YCLIENTS_PARTNER_TOKEN or None,
        company_id=int(company_id),
    )


async def _run_search_services(client: YclientsClient, args: dict[str, Any]) -> str:
    services = await client.list_services()
    query = (args.get("query") or "").strip().lower()
    if query:
        services = [s for s in services if query in (s.get("title") or "").lower()]
    if not services:
        return "У этого салона пока нет услуг для бронирования."
    # Keep the response compact — the LLM speaks it back in Russian, so
    # we hand it one item per line with the fields it actually needs.
    lines = []
    for s in services[:25]:
        sid = s.get("id")
        title = s.get("title") or "—"
        price_min = s.get("price_min")
        duration = s.get("seance_length") or s.get("duration")
        bits = [f"id={sid}", title]
        if price_min:
            bits.append(f"от {price_min} ₽")
        if duration:
            try:
                minutes = int(duration) // 60
                bits.append(f"{minutes} мин")
            except TypeError, ValueError:
                pass
        lines.append(" • ".join(bits))
    return "Услуги:\n" + "\n".join(lines)


async def _run_find_slots(client: YclientsClient, args: dict[str, Any]) -> str:
    service_id = args.get("service_id")
    date = args.get("date")
    if service_id is None or not date:
        raise IntegrationConfigError("service_id and date are required")
    staff_id = args.get("staff_id")
    times = await client.list_book_times(
        date=str(date),
        service_ids=[int(service_id)],
        staff_id=int(staff_id) if staff_id is not None else None,
    )
    if not times:
        return f"На {date} свободных слотов нет. Предложите другую дату."
    slots = []
    for t in times[:20]:
        time_str = t.get("time") or t.get("datetime")
        if time_str:
            slots.append(str(time_str))
    if not slots:
        return f"На {date} свободных слотов нет."
    return f"Свободные слоты на {date}: " + ", ".join(slots)


async def _run_book_appointment(client: YclientsClient, args: dict[str, Any]) -> str:
    service_id = args.get("service_id")
    when = args.get("datetime")
    fullname = (args.get("fullname") or "").strip()
    phone = (args.get("phone") or "").strip()
    if service_id is None or not when or not fullname or not phone:
        raise IntegrationConfigError("service_id, datetime, fullname and phone are required")
    appointment: dict[str, Any] = {
        "id": 1,
        "services": [int(service_id)],
        "datetime": str(when),
    }
    if args.get("staff_id") is not None:
        appointment["staff_id"] = int(args["staff_id"])
    record = await client.book_record(
        phone=phone,
        fullname=fullname,
        email=args.get("email"),
        appointments=[appointment],
    )
    record_id = record.get("id") or record.get("record_id") or record.get("hash")
    if record_id:
        return f"Запись подтверждена. Номер брони: {record_id}."
    return "Запись подтверждена."


_TOOL_HANDLERS = {
    SEARCH_SERVICES.name: _run_search_services,
    FIND_AVAILABLE_SLOTS.name: _run_find_slots,
    BOOK_APPOINTMENT.name: _run_book_appointment,
}


async def execute_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown YCLIENTS tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.YCLIENTS,
    name_i18n_key="integrations_yclients_name",
    description_i18n_key="integrations_yclients_description",
    auth_method=AUTH_METHOD,
    tool_prefix=YCLIENTS_TOOL_PREFIX,
    tools=YCLIENTS_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
