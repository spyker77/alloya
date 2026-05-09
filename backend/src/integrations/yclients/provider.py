import base64
import binascii
import hashlib
import hmac
import logging
from typing import Any

import orjson

from src.config import CONFIG
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    MarketplaceInstall,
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

AUTH_METHOD = AuthMethod(type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL, fields=())

YCLIENTS_MARKETPLACE_LISTING_URL = "https://www.yclients.com/marketplace/"


def _coerce_company_id(raw: Any) -> int:
    if isinstance(raw, int):
        return raw
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as e:
        raise IntegrationConfigError("company_id must be a positive integer") from e


def _require_partner_config() -> tuple[str, int, str | None]:
    partner_token = (CONFIG.YCLIENTS_PARTNER_TOKEN or "").strip()
    if not partner_token:
        raise IntegrationConfigError("YCLIENTS_PARTNER_TOKEN is not configured")
    if CONFIG.YCLIENTS_APPLICATION_ID is None:
        raise IntegrationConfigError("YCLIENTS_APPLICATION_ID is not configured")
    api_key = (CONFIG.YCLIENTS_API_KEY or "").strip() or None
    return partner_token, int(CONFIG.YCLIENTS_APPLICATION_ID), api_key


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    raise IntegrationConfigError("YCLIENTS uses marketplace install — connect via the YCLIENTS marketplace listing.")


def _decode_user_data_b64(raw: str) -> bytes:
    candidates = [raw, raw.replace(" ", "+"), raw.replace("-", "+").replace("_", "/")]
    for candidate in candidates:
        try:
            return base64.b64decode(candidate, validate=True)
        except binascii.Error, ValueError:
            continue
    raise IntegrationAuthError("YCLIENTS user_data is not valid base64")


def _verify_user_data(query: dict[str, Any], partner_token: str) -> dict[str, Any]:
    user_data_b64 = (query.get("user_data") or "").strip()
    sign = (query.get("user_data_sign") or "").strip()
    if not user_data_b64 or not sign:
        raise IntegrationAuthError("YCLIENTS install callback missing user_data or user_data_sign")
    decoded = _decode_user_data_b64(user_data_b64)
    expected = hmac.new(partner_token.encode(), decoded, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sign):
        raise IntegrationAuthError("YCLIENTS user_data_sign mismatch")
    try:
        payload = orjson.loads(decoded)
    except orjson.JSONDecodeError as e:
        raise IntegrationAuthError("YCLIENTS user_data is not valid JSON") from e
    if not isinstance(payload, dict):
        raise IntegrationAuthError("YCLIENTS user_data is not a JSON object")
    return payload


async def install_from_marketplace(query: dict[str, Any]) -> MarketplaceInstall:
    salon_id = _coerce_company_id(query.get("salon_id"))
    partner_token, application_id, api_key = _require_partner_config()

    user_data = _verify_user_data(query, partner_token)
    salon_name = str(user_data.get("salon_name") or "").strip() or f"Salon #{salon_id}"

    # Activate the install — required within 1 hour of redirect or YCLIENTS rolls it back.
    client = YclientsClient(user_token="", partner_token=partner_token)
    await client.install_application(
        salon_id=salon_id,
        application_id=application_id,
        api_key=api_key,
        webhook_urls=_webhook_urls(),
    )

    # Best-effort timezone lookup — uses the system-user token now that the install is active.
    timezone: str | None = None
    user_token = (CONFIG.YCLIENTS_USER_TOKEN or "").strip()
    if user_token:
        try:
            company_client = YclientsClient(user_token=user_token, partner_token=partner_token, company_id=salon_id)
            company = await company_client.get_company(salon_id)
            tz = company.get("timezone_name") or company.get("timezone")
            if tz:
                timezone = str(tz)
        except Exception:
            logger.exception(f"yclients_install_timezone_lookup_failed: salon={salon_id}")

    config: dict[str, Any] = {"company_id": salon_id, "application_id": application_id}
    if timezone:
        config["timezone"] = timezone

    return MarketplaceInstall(
        external_account_id=str(salon_id),
        external_account_name=salon_name,
        config=config,
        credentials={},  # per-install credentials are not used; auth via env-config system-user token
    )


async def uninstall_from_marketplace(context: IntegrationContext) -> None:
    salon_id = context.config.get("company_id")
    application_id = context.config.get("application_id")
    if salon_id is None or application_id is None:
        return
    partner_token = (CONFIG.YCLIENTS_PARTNER_TOKEN or "").strip()
    if not partner_token:
        return
    client = YclientsClient(user_token="", partner_token=partner_token)
    try:
        await client.uninstall_application(int(salon_id), int(application_id))
    except Exception:
        logger.exception(f"yclients_uninstall_failed: salon={salon_id} app={application_id}")


def _webhook_urls() -> list[str]:
    base = (CONFIG.PUBLIC_BASE_URL or "").rstrip("/")
    return [f"{base}/api/webhook/integrations/yclients"] if base else []


def _build_client(context: IntegrationContext) -> YclientsClient:
    company_id = context.config.get("company_id")
    if company_id is None:
        company_id = _coerce_company_id(context.credentials.get("company_id"))
    user_token = (CONFIG.YCLIENTS_USER_TOKEN or "").strip()
    if not user_token:
        raise IntegrationConfigError("YCLIENTS_USER_TOKEN is not configured")
    return YclientsClient(
        user_token=user_token,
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


def _translate_book_error(message: str) -> str | None:
    text = message.lower()
    if "email" in text or "почт" in text or "e-mail" in text:
        return "Этот салон требует электронную почту для записи. Спросите у клиента email и попробуйте снова."
    if "phone_conformation" in text or "phone_confirmation" in text or "код" in text or "smscode" in text:
        return (
            "Этот салон требует SMS-подтверждение для записи через систему. "
            "Передайте номер салону — они оформят запись вручную."
        )
    return None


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
    try:
        record = await client.book_record(
            phone=phone,
            fullname=fullname,
            email=args.get("email"),
            appointments=[appointment],
        )
    except IntegrationConfigError as e:
        hint = _translate_book_error(str(e))
        if hint is None:
            raise
        return hint
    record_id = record.get("id") or record.get("record_id") or record.get("hash")
    if record_id:
        return f"Запись подтверждена. Номер брони: {record_id}."
    return "Запись подтверждена."


TOOL_HANDLERS = {
    SEARCH_SERVICES.name: _run_search_services,
    FIND_AVAILABLE_SLOTS.name: _run_find_slots,
    BOOK_APPOINTMENT.name: _run_book_appointment,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> str:
    handler = TOOL_HANDLERS.get(tool_name)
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
    marketplace_listing_url=YCLIENTS_MARKETPLACE_LISTING_URL,
    marketplace_installer=install_from_marketplace,
    marketplace_uninstaller=uninstall_from_marketplace,
)
