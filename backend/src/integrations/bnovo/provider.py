import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    ProviderSpec,
)
from src.integrations.bnovo.client import BnovoClient
from src.integrations.bnovo.tools import (
    BNOVO_TOOL_PREFIX,
    BNOVO_TOOLS,
    CHECK_AVAILABILITY,
    FIND_BOOKING_BY_PHONE,
)

logger = logging.getLogger(__name__)


# Bnovo's free /api/v1/bookings tier caps date_to - date_from at 45 days for
# room-type availability and similar windows for booking searches. We pick
# conservative defaults that fit inside that window.
_DEFAULT_BOOKING_LOOKBACK_DAYS = 30
_DEFAULT_BOOKING_LOOKAHEAD_DAYS = 60
_AVAILABILITY_MAX_DAYS = 45


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="account_id",
            label_i18n_key="integrations_bnovo_field_account_id",
            kind="text",
            placeholder="32145",
            help_i18n_key="integrations_bnovo_field_account_id_help",
        ),
        AuthField(
            key="api_password",
            label_i18n_key="integrations_bnovo_field_password",
            kind="secret",
            help_i18n_key="integrations_bnovo_field_password_help",
        ),
    ),
)


def _parse_account_id(raw: Any) -> int:
    if raw is None or raw == "":
        raise IntegrationConfigError("Bnovo account_id is required")
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise IntegrationConfigError("Bnovo account_id must be an integer") from exc


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    account_id = _parse_account_id(credentials.get("account_id"))
    api_password = str(credentials.get("api_password") or "").strip()
    if not api_password:
        raise IntegrationConfigError("api_password is required")

    client = BnovoClient(account_id=account_id, api_password=api_password)
    # The auth call alone is enough to prove the credentials work; we then
    # try to fetch room types so the connection has a friendly display name.
    await client._ensure_token()

    display_name = f"Bnovo #{account_id}"
    try:
        room_types = await client.list_room_types(limit=1, offset=0)
    except IntegrationAuthError:
        raise
    except Exception:
        room_types = []

    if room_types:
        first = room_types[0]
        hotel_id = first.get("hotel_id")
        if hotel_id:
            display_name = f"Bnovo hotel #{hotel_id}"

    return ConnectResult(
        external_account_id=str(account_id),
        external_account_name=display_name,
        config={"account_id": account_id},
    )


def _build_client(context: IntegrationContext) -> BnovoClient:
    creds = context.credentials
    account_id = _parse_account_id(creds.get("account_id"))
    api_password = creds.get("api_password")
    if not api_password:
        raise IntegrationConfigError("Bnovo connection is missing api_password")
    return BnovoClient(account_id=account_id, api_password=str(api_password))


def _normalise_phone(phone: str) -> str:
    # Bnovo stores phones in raw form (e.g. "+7(901)123-34-56"). To compare
    # against caller numbers we strip everything that isn't a digit.
    return re.sub(r"\D+", "", phone or "")


def _validate_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise IntegrationConfigError(f"Invalid ISO date: {value!r}") from exc


def _format_room_types_summary(
    availability: dict[str, Any],
    type_names: dict[int, str],
) -> str:
    if not availability:
        return "По указанным датам свободных номеров нет."

    free_lines: list[str] = []
    for room_type_id, info in availability.items():
        if not isinstance(info, dict):
            continue
        per_day = info.get("availability") or {}
        if not isinstance(per_day, dict) or not per_day:
            continue
        # The min count across requested days is what's actually bookable
        # for the entire stay — partial-night availability isn't useful.
        try:
            min_free = min(int(v) for v in per_day.values())
        except TypeError, ValueError:
            continue
        if min_free <= 0:
            continue
        try:
            rt_id = int(room_type_id)
        except TypeError, ValueError:
            rt_id = 0
        name = type_names.get(rt_id) or f"тип {room_type_id}"
        free_lines.append(f"• {name}: {min_free} шт.")

    if not free_lines:
        return "По указанным датам свободных номеров нет."
    return "Свободные номера:\n" + "\n".join(free_lines)


async def _run_check_availability(client: BnovoClient, args: dict[str, Any]) -> str:
    date_from_raw = (args.get("date_from") or "").strip()
    date_to_raw = (args.get("date_to") or "").strip()
    if not date_from_raw or not date_to_raw:
        raise IntegrationConfigError("date_from and date_to are required")

    date_from = _validate_iso_date(date_from_raw)
    date_to = _validate_iso_date(date_to_raw)
    if date_to <= date_from:
        raise IntegrationConfigError("date_to must be after date_from")
    if (date_to - date_from).days > _AVAILABILITY_MAX_DAYS:
        raise IntegrationConfigError(f"date range cannot exceed {_AVAILABILITY_MAX_DAYS} days")

    availability = await client.list_room_type_availability(date_from.isoformat(), date_to.isoformat())
    room_types = await client.list_room_types(limit=30, offset=0)
    type_names: dict[int, str] = {}
    for rt in room_types:
        rt_id = rt.get("id")
        rt_name = rt.get("name")
        if rt_id is not None and rt_name:
            try:
                type_names[int(rt_id)] = str(rt_name)
            except TypeError, ValueError:
                continue

    return _format_room_types_summary(availability, type_names)


async def _run_find_booking_by_phone(client: BnovoClient, args: dict[str, Any]) -> str:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")
    needle = _normalise_phone(phone)
    if not needle:
        raise IntegrationConfigError("phone must contain at least one digit")

    today = datetime.now(UTC).date()
    date_from_raw = (args.get("date_from") or "").strip()
    date_to_raw = (args.get("date_to") or "").strip()
    date_from = (
        _validate_iso_date(date_from_raw) if date_from_raw else today - timedelta(days=_DEFAULT_BOOKING_LOOKBACK_DAYS)
    )
    date_to = (
        _validate_iso_date(date_to_raw) if date_to_raw else today + timedelta(days=_DEFAULT_BOOKING_LOOKAHEAD_DAYS)
    )
    if date_to <= date_from:
        raise IntegrationConfigError("date_to must be after date_from")

    envelope = await client.list_bookings(
        date_from=date_from.isoformat(),
        date_to=date_to.isoformat(),
        data_type="checkmate",
        limit=50,
        offset=0,
    )
    bookings = envelope.get("bookings") if isinstance(envelope, dict) else None
    if not isinstance(bookings, list) or not bookings:
        return f"Бронирований по номеру {phone} в этот период не нашлось."

    for booking in bookings:
        if not isinstance(booking, dict):
            continue
        customer = booking.get("customer") or {}
        candidate = _normalise_phone(str(customer.get("phone") or ""))
        if candidate and candidate.endswith(needle[-10:]):
            name = (
                " ".join(
                    p
                    for p in (
                        str(customer.get("name") or "").strip(),
                        str(customer.get("surname") or "").strip(),
                    )
                    if p
                )
                or "(без имени)"
            )
            dates = booking.get("dates") or {}
            arrival = str(dates.get("arrival") or "?")[:10]
            departure = str(dates.get("departure") or "?")[:10]
            number = booking.get("number") or booking.get("id")
            room_name = booking.get("room_name") or "(номер не назначен)"
            return f"Найдено бронирование {number}: {name}, заезд {arrival} → выезд {departure}, номер {room_name}."

    return f"Бронирований по номеру {phone} в этот период не нашлось."


_TOOL_HANDLERS = {
    CHECK_AVAILABILITY.name: _run_check_availability,
    FIND_BOOKING_BY_PHONE.name: _run_find_booking_by_phone,
}


async def execute_tool(
    context: IntegrationContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown Bnovo tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.BNOVO,
    name_i18n_key="integrations_bnovo_name",
    description_i18n_key="integrations_bnovo_description",
    auth_method=AUTH_METHOD,
    tool_prefix=BNOVO_TOOL_PREFIX,
    tools=BNOVO_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
)
