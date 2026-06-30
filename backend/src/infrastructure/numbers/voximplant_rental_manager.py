import logging
from typing import Any

import httpx

from src.config import CONFIG
from src.infrastructure.numbers.voximplant_api import VoximplantApi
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


def _major_to_minor(value: Any) -> int:
    if value is None:
        return 0
    return round(float(value) * MINOR_UNITS_PER_MAJOR)


class VoximplantRentalManager:
    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self._api = VoximplantApi(http_client)

    async def list_catalog(self, country_code: str) -> RentalCatalog:
        response = await self._api.post_idempotent("GetPhoneNumberCategories", {"country_code": country_code})
        items = response.get("result") or []
        categories: list[RentalCategory] = []
        for raw in items:
            name = raw.get("phone_category_name")
            title = raw.get("phone_category_localized_name") or name or ""
            if not name:
                continue
            categories.append(
                RentalCategory(
                    name=name,
                    title=title,
                    monthly_fee_minor=_major_to_minor(raw.get("phone_period_subscription_price")),
                    setup_fee_minor=_major_to_minor(raw.get("phone_installation_price")),
                    requires_regulation=bool(raw.get("can_list_phone_numbers")),
                )
            )
        return RentalCatalog(country_code=country_code, categories=categories)

    async def list_regions(self, country_code: str, category_name: str) -> list[RentalRegion]:
        response = await self._api.post_idempotent(
            "GetPhoneNumberRegions",
            {"country_code": country_code, "phone_category_name": category_name, "omit_empty": "true"},
        )
        items = response.get("result") or []
        regions: list[RentalRegion] = []
        for raw in items:
            region_id = raw.get("phone_region_id")
            if region_id is None:
                continue
            regions.append(
                RentalRegion(
                    region_id=str(region_id),
                    name=raw.get("phone_region_name") or "",
                    monthly_fee_minor=_major_to_minor(raw.get("phone_period_subscription_price")),
                    setup_fee_minor=_major_to_minor(raw.get("phone_installation_price")),
                )
            )
        return regions

    async def list_available(self, spec: RentalAttachSpec, limit: int = 20) -> list[AvailableNumber]:
        # Voximplant assigns a number from the category at attach time (AttachPhoneNumber, phone_count=1) — it
        # doesn't expose a pickable pool, so browse-and-pick isn't supported. [] → the UI auto-assigns.
        return []

    async def quote(self, spec: RentalAttachSpec) -> RentalQuote:
        regions = await self.list_regions(spec.country_code, spec.category_name)
        region = next((r for r in regions if r.region_id == spec.region_id), None)
        if region is None:
            raise RentalCategoryUnavailableError(
                f"No Voximplant region {spec.region_id} for category {spec.category_name}"
            )
        return RentalQuote(monthly_fee_minor=region.monthly_fee_minor, setup_fee_minor=region.setup_fee_minor)

    async def attach(self, spec: RentalAttachSpec) -> AttachedRental:
        params: dict[str, Any] = {
            "country_code": spec.country_code,
            "phone_category_name": spec.category_name,
            "phone_region_id": spec.region_id,
            "phone_count": 1,
        }
        if CONFIG.VOXIMPLANT_REGULATION_ADDRESS_ID:
            params["regulation_address_id"] = CONFIG.VOXIMPLANT_REGULATION_ADDRESS_ID

        # AttachPhoneNumber rents a new number; non-idempotent.
        try:
            response = await self._api.post_non_idempotent("AttachPhoneNumber", params)
        except NumberManagementError as e:
            # 130/131 = no numbers in the requested category.
            msg = str(e).lower()
            if "no available phone" in msg or "code 130" in msg or "code 131" in msg:
                raise RentalCategoryUnavailableError(str(e)) from e
            raise

        items = response.get("result") or []
        if not items:
            raise NumberManagementError(f"AttachPhoneNumber returned no records: {response}")
        record = items[0]

        phone_id = record.get("phone_id")
        e164 = record.get("phone_number")
        if phone_id is None or not e164:
            raise NumberManagementError(f"AttachPhoneNumber response missing phone_id/phone_number: {record}")
        e164_with_plus = e164 if str(e164).startswith("+") else f"+{e164}"

        return AttachedRental(
            provider_resource_id=str(phone_id),
            e164_number=e164_with_plus,
            monthly_fee_minor=_major_to_minor(record.get("phone_period_subscription_price")),
            setup_fee_minor=_major_to_minor(record.get("phone_installation_price")),
            extra={"raw": record},
        )

    async def deactivate(self, attached: AttachedRental) -> None:
        # Idempotent: Voximplant returns code 102 ("not found") for an
        # already-released number; swallow so retries don't fail.
        try:
            await self._api.post_idempotent("DeactivatePhoneNumber", {"phone_id": attached.provider_resource_id})
        except NumberManagementError as e:
            if "not found" in str(e).lower() or "code 102" in str(e).lower():
                logger.info(
                    f"Voximplant phone {attached.provider_resource_id} already deactivated; treating as success",
                )
                return
            raise

    async def list_owned(self) -> list[AttachedRental]:
        response = await self._api.post_idempotent("GetPhoneNumbers", {"count": "1000"})
        items = response.get("result") or []
        owned: list[AttachedRental] = []
        for raw in items:
            phone_id = raw.get("phone_id")
            e164 = raw.get("phone_number")
            if phone_id is None or not e164:
                continue
            e164_with_plus = e164 if str(e164).startswith("+") else f"+{e164}"
            owned.append(
                AttachedRental(
                    provider_resource_id=str(phone_id),
                    e164_number=e164_with_plus,
                    monthly_fee_minor=_major_to_minor(raw.get("phone_period_subscription_price")),
                )
            )
        return owned
