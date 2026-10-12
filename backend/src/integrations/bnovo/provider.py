import logging
from datetime import date, timedelta
from typing import Any

from src.enums.integration import IntegrationAuthFieldKindEnum, IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations.base import (
    AuthField,
    AuthMethod,
    ConnectResult,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationOutcome,
    ProviderSpec,
    phone_identity_digits,
    positive_vendor_id,
)
from src.integrations.bnovo.client import BOOKINGS_MAX_LIMIT, TARIFF_DENIED_MESSAGE, BnovoClient, meta_total
from src.integrations.bnovo.tools import (
    AVAILABILITY_MAX_DAYS,
    BNOVO_TOOL_PREFIX,
    BNOVO_TOOLS,
    CHECK_AVAILABILITY,
    DEFAULT_BOOKING_LOOKAHEAD_DAYS,
    DEFAULT_BOOKING_LOOKBACK_DAYS,
    FIND_BOOKING_BY_PHONE,
)
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


BOOKINGS_MAX_PAGES = 8

TIER_START = "start"
TIER_PROFESSIONAL = "professional"


AUTH_METHOD = AuthMethod(
    type=IntegrationAuthTypeEnum.STATIC_TOKEN,
    fields=(
        AuthField(
            key="account_id",
            label_i18n_key="integrations_bnovo_field_account_id",
            kind=IntegrationAuthFieldKindEnum.TEXT,
            placeholder="32145",
            help_i18n_key="integrations_bnovo_field_account_id_help",
        ),
        AuthField(
            key="api_password",
            label_i18n_key="integrations_bnovo_field_password",
            kind=IntegrationAuthFieldKindEnum.SECRET,
            help_i18n_key="integrations_bnovo_field_password_help",
        ),
    ),
)


def _parse_account_id(raw: Any) -> int:
    account_id = positive_vendor_id(raw.strip() if isinstance(raw, str) else raw)
    if account_id is None:
        raise IntegrationConfigError("Bnovo account_id must be a positive integer")
    return account_id


async def validate_credentials(credentials: dict[str, Any]) -> ConnectResult:
    account_id = _parse_account_id(credentials.get("account_id"))
    api_password = str(credentials.get("api_password") or "").strip()
    if not api_password:
        raise IntegrationConfigError("api_password is required")

    client = BnovoClient(account_id=account_id, api_password=api_password)
    await client._ensure_token()

    envelope = await client.list_room_types(1, 0)
    room_types = [rt for rt in (envelope.get("room_types") or []) if isinstance(rt, dict)]

    display_name = f"Bnovo #{account_id}"
    if room_types:
        hotel_id = room_types[0].get("hotel_id")
        if hotel_id:
            display_name = f"Bnovo hotel #{hotel_id}"

    return ConnectResult(
        external_account_id=str(account_id),
        external_account_name=display_name,
        config={"account_id": account_id, "tier": TIER_PROFESSIONAL},
    )


def _build_client(context: IntegrationContext) -> BnovoClient:
    creds = context.credentials
    account_id = _parse_account_id(creds.get("account_id"))
    api_password = creds.get("api_password")
    if not api_password:
        raise IntegrationConfigError("Bnovo connection is missing api_password")
    return BnovoClient(account_id=account_id, api_password=str(api_password))


def _normalise_phone(phone: str) -> str:
    return phone_identity_digits(phone or "")


def _validate_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise IntegrationConfigError(f"Invalid ISO date: {value!r}") from e


def _format_room_types_summary(availability: dict[str, Any], type_names: dict[int, str], checkout_date: str) -> str:
    if not availability:
        return "По указанным датам свободных номеров нет."

    free_lines: list[str] = []
    unnamed_free = 0
    for room_type_id, info in availability.items():
        if not isinstance(info, dict):
            continue
        per_day = info.get("availability") or {}
        if not isinstance(per_day, dict) or not per_day:
            continue
        nights = {day: free for day, free in per_day.items() if day != checkout_date}
        if not nights:
            continue
        try:
            min_free = min(int(v) for v in nights.values())
        except TypeError, ValueError:
            continue
        if min_free <= 0:
            continue
        try:
            rt_id = int(room_type_id)
        except TypeError, ValueError:
            continue
        name = type_names.get(rt_id)
        if not name:
            unnamed_free += min_free
            continue
        free_lines.append(f"• {name}: {min_free} шт.")

    if free_lines:
        return "Свободные номера:\n" + "\n".join(free_lines)
    if unnamed_free:
        return "Свободные номера на эти даты есть, но я не могу назвать категории — уточните у администратора."
    return "По указанным датам свободных номеров нет."


async def _run_check_availability(
    client: BnovoClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    date_from_raw = (args.get("date_from") or "").strip()
    date_to_raw = (args.get("date_to") or "").strip()
    if not date_from_raw or not date_to_raw:
        raise IntegrationConfigError("date_from and date_to are required")

    date_from = _validate_iso_date(date_from_raw)
    date_to = _validate_iso_date(date_to_raw)
    if date_to <= date_from:
        raise IntegrationConfigError("date_to must be after date_from")
    if (date_to - date_from).days > AVAILABILITY_MAX_DAYS:
        raise IntegrationConfigError(f"date range cannot exceed {AVAILABILITY_MAX_DAYS} days")

    if context.config.get("tier") == TIER_START:
        raise IntegrationBusinessError(TARIFF_DENIED_MESSAGE)

    availability = await client.list_room_type_availability(date_from.isoformat(), date_to.isoformat())
    room_types = await client.list_all_room_types()
    type_names: dict[int, str] = {}
    for rt in room_types:
        rt_id = rt.get("id")
        rt_name = rt.get("name")
        if rt_id is not None and rt_name:
            try:
                type_names[int(rt_id)] = str(rt_name)
            except TypeError, ValueError:
                continue

    return IntegrationOutcome.read(_format_room_types_summary(availability, type_names, date_to.isoformat()))


async def _run_find_booking_by_phone(
    client: BnovoClient,
    context: IntegrationContext,
    args: dict[str, Any],
) -> IntegrationOutcome:
    phone = (args.get("phone") or "").strip()
    if not phone:
        raise IntegrationConfigError("phone is required")
    needle = _normalise_phone(phone)
    if not 10 <= len(needle) <= 15:
        raise IntegrationConfigError("phone must include the full country code and number")

    today = utcnow().date()
    date_from_raw = (args.get("date_from") or "").strip()
    date_to_raw = (args.get("date_to") or "").strip()
    date_from = (
        _validate_iso_date(date_from_raw) if date_from_raw else today - timedelta(days=DEFAULT_BOOKING_LOOKBACK_DAYS)
    )
    date_to = _validate_iso_date(date_to_raw) if date_to_raw else today + timedelta(days=DEFAULT_BOOKING_LOOKAHEAD_DAYS)
    if date_to <= date_from:
        raise IntegrationConfigError("date_to must be after date_from")

    scanned = 0
    matches: dict[str, dict[str, Any]] = {}
    for page in range(BOOKINGS_MAX_PAGES):
        envelope = await client.list_bookings(
            date_from=date_from.isoformat(),
            date_to=date_to.isoformat(),
            data_type="checkmate",
            limit=BOOKINGS_MAX_LIMIT,
            offset=page * BOOKINGS_MAX_LIMIT,
        )
        bookings = envelope.get("bookings")
        if not isinstance(bookings, list):
            raise IntegrationConfigError("Bnovo returned no bookings collection")
        for booking in bookings:
            match = _match_booking([booking], needle)
            if match is not None:
                identity = str(match.get("id") or match.get("number") or "")
                if not identity:
                    raise IntegrationConfigError("Bnovo booking has no identity")
                matches[identity] = match
        if len(matches) > 1:
            return IntegrationOutcome.read("Найдено несколько бронирований. Уточните даты проживания")
        scanned += len(bookings)
        total = meta_total(envelope)
        if (
            not bookings
            or (total is not None and scanned >= total)
            or (total is None and len(bookings) < BOOKINGS_MAX_LIMIT)
        ):
            if matches:
                return IntegrationOutcome.read(_describe_booking(next(iter(matches.values()))))
            return IntegrationOutcome.read(f"Бронирований по номеру {phone} в этот период не нашлось.")

    logger.warning(f"bnovo_booking_scan_capped: pages={BOOKINGS_MAX_PAGES} scanned={scanned}")
    return IntegrationOutcome.read(
        f"Не удалось просмотреть все брони за этот период по номеру {phone}. "
        "Попросите гостя сузить даты проживания для поиска по телефону."
    )


def _match_booking(bookings: list[Any], needle: str) -> dict[str, Any] | None:
    for booking in bookings:
        if not isinstance(booking, dict):
            continue
        customer = booking.get("customer") or {}
        candidate = _normalise_phone(str(customer.get("phone") or ""))
        if 10 <= len(needle) <= 15 and candidate == needle:
            return booking
    return None


def _describe_booking(booking: dict[str, Any]) -> str:
    customer = booking.get("customer") or {}
    name = (
        " ".join(p for p in (str(customer.get("name") or "").strip(), str(customer.get("surname") or "").strip()) if p)
        or "(без имени)"
    )
    dates = booking.get("dates") or {}
    arrival = str(dates.get("arrival") or "?")[:10]
    departure = str(dates.get("departure") or "?")[:10]
    number = booking.get("number") or booking.get("id")
    room_name = booking.get("room_name") or "(номер не назначен)"
    status = booking.get("status")
    status_name = status.get("name") if isinstance(status, dict) else None
    if dates.get("cancel_date"):
        status_name = "отменено"
    status_text = str(status_name or "статус не подтверждён")
    return (
        f"Найдено бронирование {number}: {name}, заезд {arrival} → выезд {departure}, номер {room_name}, {status_text}."
    )


TOOL_HANDLERS = {
    CHECK_AVAILABILITY.name: _run_check_availability,
    FIND_BOOKING_BY_PHONE.name: _run_find_booking_by_phone,
}


async def execute_tool(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise IntegrationConfigError(f"Unknown Bnovo tool: {tool_name}")
    client = _build_client(context)
    return await handler(client, context, arguments)


SPEC = ProviderSpec(
    provider=IntegrationProviderEnum.BNOVO,
    name_i18n_key="integrations_bnovo_name",
    description_i18n_key="integrations_bnovo_description",
    auth_method=AUTH_METHOD,
    tool_prefix=BNOVO_TOOL_PREFIX,
    tools=BNOVO_TOOLS,
    validator=validate_credentials,
    executor=execute_tool,
    ready=False,
)
