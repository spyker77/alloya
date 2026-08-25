import logging
from typing import Any

import httpx2

from src.config import CONFIG
from src.infrastructure.numbers.exolve_api import NUMBER_BASE_URL, ExolveApi
from src.services.numbers import (
    AttachedRental,
    AvailableNumber,
    NumberManagementError,
    RentalAttachSpec,
    RentalCatalog,
    RentalCategory,
    RentalCategoryUnavailableError,
    RentalQuote,
    RentalRegion,
)

logger = logging.getLogger(__name__)

MINOR_UNITS_PER_MAJOR = 100
LOCK_SECONDS = 120  # Exolve reservation window (60-600); we Buy immediately after Lock
BROWSE_LIMIT = 50  # max GetFree results for browse + to re-find a customer's pick at attach time
FORWARDING_TYPE_STATIC_IP = 4  # Exolve call_forwarding_type: route a DID's inbound to a static SIP IP (livekit-sip)
FORWARDING_TIMEOUT_SECONDS = 60  # seconds Exolve rings our trunk before giving up
SIP_PORT = 5060  # port livekit-sip listens on (deploy/livekit/sip.yaml); Exolve forwards DIDs here — fixed, not per-env


def _major_to_minor(value: Any) -> int:
    if value is None:
        return 0
    return round(float(value) * MINOR_UNITS_PER_MAJOR)


def _e164(number_code: Any) -> str:
    s = str(number_code).lstrip("+")
    return f"+{s}"


class ExolveRentalManager:
    # Maps the Exolve Numbering API onto RentablePhoneNumberManager. Exolve splits a number into
    # type (mobile/landline/8-800) + category (tier) + region; we fold type+category into the catalog
    # `name` so `attach` can recover them. Per-number price lives on GetFree, not the reference catalog,
    # so catalog/region fees are 0 here and the real price is returned by `attach`.
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._api = ExolveApi(http_client, NUMBER_BASE_URL)

    async def list_catalog(self, country_code: str) -> RentalCatalog:
        data = await self._api.post_idempotent("reference/v1/GetList", {})
        categories: list[RentalCategory] = []
        for raw in data.get("categories") or []:
            type_id = raw.get("type_id")
            category_id = raw.get("category_id")
            if type_id is None or category_id is None:
                continue
            categories.append(
                RentalCategory(
                    name=f"{type_id}:{category_id}",  # encodes type+category for attach()
                    title=f"{raw.get('type_name') or ''} {raw.get('category_name') or ''}".strip(),
                    monthly_fee_minor=0,
                    setup_fee_minor=0,
                )
            )
        return RentalCatalog(country_code=country_code, categories=categories)

    async def list_regions(self, country_code: str, category_name: str) -> list[RentalRegion]:
        data = await self._api.post_idempotent("reference/v1/GetList", {})
        regions: list[RentalRegion] = []
        for raw in data.get("regions") or []:
            region_id = raw.get("region_id")
            if region_id is None:
                continue
            regions.append(
                RentalRegion(
                    region_id=str(region_id),
                    name=raw.get("description") or raw.get("region_name") or "",
                    monthly_fee_minor=0,
                    setup_fee_minor=0,
                )
            )
        return regions

    async def _get_free(self, spec: RentalAttachSpec, limit: int) -> list[dict[str, Any]]:
        type_id, _, category_id = spec.category_name.partition(":")
        try:
            query: dict[str, Any] = {"type_id": int(type_id), "region_id": int(spec.region_id), "limit": limit}
            if category_id:
                query["category_id"] = int(category_id)
        except ValueError as e:
            raise NumberManagementError(
                f"Malformed Exolve attach spec (category={spec.category_name!r}, region={spec.region_id!r})"
            ) from e
        free = await self._api.post_idempotent("v1/GetFree", query)
        return free.get("numbers") or []

    async def _first_free(self, spec: RentalAttachSpec) -> dict[str, Any]:
        numbers = await self._get_free(spec, limit=1)
        if not numbers:
            raise RentalCategoryUnavailableError(
                f"No available Exolve numbers for {spec.category_name}/{spec.region_id}"
            )
        chosen = numbers[0]
        if not chosen.get("number_code"):
            raise NumberManagementError(f"GetFree returned a record without number_code: {chosen}")
        return chosen

    async def _select(self, spec: RentalAttachSpec) -> dict[str, Any]:
        if spec.number_code:
            for n in await self._get_free(spec, limit=BROWSE_LIMIT):
                if str(n.get("number_code")) == spec.number_code:
                    return n
            raise RentalCategoryUnavailableError(
                f"Chosen Exolve number {spec.number_code} is no longer available "
                f"for {spec.category_name}/{spec.region_id}"
            )
        return await self._first_free(spec)

    async def list_available(self, spec: RentalAttachSpec, limit: int = 20) -> list[AvailableNumber]:
        return [
            AvailableNumber(
                number_code=str(n["number_code"]),
                e164_number=_e164(n["number_code"]),
                monthly_fee_minor=_major_to_minor(n.get("subscription_fee")),
                setup_fee_minor=_major_to_minor(n.get("install_fee")),
            )
            for n in await self._get_free(spec, limit=limit)
            if n.get("number_code")
        ]

    async def quote(self, spec: RentalAttachSpec) -> RentalQuote:
        chosen = await self._select(spec)
        return RentalQuote(
            monthly_fee_minor=_major_to_minor(chosen.get("subscription_fee")),
            setup_fee_minor=_major_to_minor(chosen.get("install_fee")),
        )

    async def attach(self, spec: RentalAttachSpec) -> AttachedRental:
        if not CONFIG.EXOLVE_ALLOW_NUMBER_PURCHASE:
            raise NumberManagementError(
                "Exolve number purchase is disabled (set EXOLVE_ALLOW_NUMBER_PURCHASE=true to enable)"
            )

        chosen = await self._select(spec)
        number_code = chosen["number_code"]
        lock = await self._api.post_non_idempotent(
            "v1/Lock", {"number_code": int(number_code), "seconds": LOCK_SECONDS}
        )
        reserve_uid = lock.get("Id")
        if reserve_uid is None:
            raise NumberManagementError(f"Lock returned no reservation id: {lock}")

        try:
            await self._api.post_non_idempotent(
                "v1/Buy", {"number_code": int(number_code), "reserve_uid": int(reserve_uid)}
            )
        except Exception:
            await self._unlock(number_code, reserve_uid)
            raise

        try:
            await self._set_call_forwarding(int(number_code))
        except Exception:
            logger.warning(
                f"Exolve DID {number_code} bought but forwarding setup failed — owned at Exolve, unrouted; "
                f"the Exolve dashboard's owned-numbers list will surface it"
            )
            raise

        return AttachedRental(
            provider_resource_id=str(number_code),
            e164_number=_e164(number_code),
            monthly_fee_minor=_major_to_minor(chosen.get("subscription_fee")),
            setup_fee_minor=_major_to_minor(chosen.get("install_fee")),
            extra={"raw": chosen},
        )

    async def _unlock(self, number_code: Any, reserve_uid: Any) -> None:
        try:
            await self._api.post_non_idempotent("v1/Unlock", {"number_code": int(number_code), "uid": int(reserve_uid)})
        except Exception:
            logger.warning(f"Exolve Unlock failed for {number_code} after a failed Buy; reservation will auto-expire")

    async def _set_call_forwarding(self, number_code: int) -> None:
        if not CONFIG.LIVEKIT_SIP_STATIC_IP:
            raise NumberManagementError(
                f"LIVEKIT_SIP_STATIC_IP unset — refusing to leave Exolve DID {number_code} unrouted for inbound"
            )
        await self._api.post_idempotent(
            "v1/SetCallForwarding",
            {
                "number_code": number_code,
                "call_forwarding_type": FORWARDING_TYPE_STATIC_IP,
                "call_forwarding_static": {
                    "static_ip": CONFIG.LIVEKIT_SIP_STATIC_IP,
                    "port": SIP_PORT,
                    "timeout": FORWARDING_TIMEOUT_SECONDS,
                    "did": number_code,
                },
            },
        )

    async def ensure_forwarding(self, attached: AttachedRental) -> None:
        # Re-points an already-owned DID (pool claim) at our SIP edge; idempotent.
        await self._set_call_forwarding(int(str(attached.provider_resource_id).lstrip("+")))

    async def list_owned(self) -> list[AttachedRental]:
        data = await self._api.post_idempotent("customer/v1/GetList", {})  # customer-scoped: the purchased numbers
        owned: list[AttachedRental] = []
        for raw in data.get("numbers") or []:
            number = raw.get("number_name")  # purchased numbers use number_name (the bare E.164 string)
            if not number:
                continue
            owned.append(
                AttachedRental(
                    provider_resource_id=str(number),
                    e164_number=_e164(number),
                    monthly_fee_minor=_major_to_minor(raw.get("subscription_fee")),
                )
            )
        return owned
