import logging
from dataclasses import asdict
from datetime import timedelta
from uuid import UUID, uuid4

import orjson
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import (
    BILLABLE_RENTED_SOURCES,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    PhoneUnavailableReasonEnum,
    TelephonyProviderEnum,
)
from src.infrastructure.db import get_db
from src.infrastructure.numbers.factory import get_number_manager, get_rental_manager, rental_provider_for
from src.infrastructure.redis import redis_context
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import (
    ByocForwardingCreate,
    ByocSipCreate,
    ExternalNumberCreate,
    PhoneNumberRentalRequest,
    PhoneNumberUpdate,
)
from src.services.billing import can_workspace_rent_phones
from src.services.live import publish_phone_status_changed
from src.services.numbers import (
    AttachedRental,
    AttachedSipTrunk,
    AvailableNumber,
    InsufficientBalanceError,
    NumberManagementError,
    RentablePhoneNumberManager,
    RentalAttachSpec,
    RentalCatalog,
    RentalCategory,
    RentalQuote,
    RentalRegion,
    SipAuthenticationError,
    SipReachabilityError,
    SipTestResult,
    SipTrunkSpec,
    TelephonyNumberManager,
    UnsupportedCountryError,
)
from src.utils.db_utils import paginate
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class PhoneNumberService:
    def __init__(
        self,
        db: AsyncSession,
        number_manager_factory: type | None = None,
        rental_manager_factory: type | None = None,
        crypto: IntegrationCrypto | None = None,
    ):
        self.db = db
        # Tests can inject stubs via the factory hooks; production resolves
        # real implementations from ``infrastructure.numbers.factory``.
        self._number_manager_factory = number_manager_factory or get_number_manager
        self._rental_manager_factory = rental_manager_factory or get_rental_manager
        self._crypto = crypto

    @property
    def crypto(self) -> IntegrationCrypto:
        if self._crypto is None:
            self._crypto = get_default_crypto()
        return self._crypto

    async def get_phone_number_by_id(self, phone_number_id: UUID, workspace_id: UUID) -> PhoneNumber | None:
        result = await self.db.execute(
            select(PhoneNumber).where(
                PhoneNumber.id == phone_number_id,
                PhoneNumber.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_phone_number_by_number(self, phone_number: str) -> PhoneNumber | None:
        result = await self.db.execute(
            select(PhoneNumber).where(
                PhoneNumber.phone_number == phone_number,
                PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
            )
        )
        return result.scalar_one_or_none()

    async def get_phone_number_by_number_any_status(self, phone_number: str) -> PhoneNumber | None:
        result = await self.db.execute(select(PhoneNumber).where(PhoneNumber.phone_number == phone_number))
        return result.scalar_one_or_none()

    async def list_phone_numbers(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[PhoneNumber], int]:
        query = (
            select(PhoneNumber).where(PhoneNumber.workspace_id == workspace_id).order_by(PhoneNumber.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def update_phone_number(
        self,
        phone_number_id: UUID,
        data: PhoneNumberUpdate,
        workspace_id: UUID,
    ) -> PhoneNumber | None:
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone:
            return None

        update_data = data.model_dump(exclude_unset=True)
        for key, value in update_data.items():
            setattr(phone, key, value)

        await self.db.commit()
        logger.info(f"Updated phone number {phone.id}")
        return phone

    async def register_external_number(self, data: ExternalNumberCreate, workspace_id: UUID) -> PhoneNumber:
        phone = PhoneNumber(
            phone_number=data.phone_number,
            workspace_id=workspace_id,
            assistant_id=data.assistant_id,
            friendly_name=data.friendly_name,
            provider=TelephonyProviderEnum.LIVEKIT,
            capabilities=data.capabilities.model_dump(),
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.ACTIVE,
            country_code=_country_code_for(data.phone_number),
        )
        self.db.add(phone)
        await self.db.commit()
        await self.db.refresh(phone)
        logger.info(f"Registered external number {phone.phone_number} ({phone.id})")
        return phone

    async def attach_byoc_sip(self, data: ByocSipCreate, workspace_id: UUID) -> PhoneNumber:
        ciphertext: bytes | None = None
        version: int | None = None
        if data.sip_password:
            ciphertext, version = self.crypto.encrypt_string(data.sip_password)

        country_code = _country_code_for(data.phone_number)

        phone = PhoneNumber(
            phone_number=data.phone_number,
            workspace_id=workspace_id,
            assistant_id=data.assistant_id,
            friendly_name=data.friendly_name,
            provider=TelephonyProviderEnum.VOXIMPLANT,
            capabilities=data.capabilities.model_dump(),
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.PENDING,
            country_code=country_code,
            sip_uri=data.sip_uri,
            sip_username=data.sip_username,
            sip_password_ciphertext=ciphertext,
            sip_password_version=version,
            sip_transport=data.sip_transport,
            sip_register_required=data.sip_register_required,
            sip_outbound_proxy=data.sip_outbound_proxy,
        )
        self.db.add(phone)
        await self.db.commit()
        await self.db.refresh(phone)

        phone.status = PhoneNumberStatusEnum.PROVISIONING
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)

        try:
            manager = self._resolve_manager(phone.phone_number)
            attached = await manager.attach_byoc_sip(_spec_from_request(data))
        except UnsupportedCountryError as e:
            await self._mark_failed(phone, reason=f"Unsupported country: {e}")
            return phone
        except (SipAuthenticationError, SipReachabilityError, NumberManagementError) as e:
            await self._mark_failed(phone, reason=str(e))
            return phone

        phone.sip_provider_resource_id = attached.provider_resource_id
        phone.status = PhoneNumberStatusEnum.ACTIVE
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)
        logger.info(f"BYOC SIP attached: phone={phone.id}, resource_id={attached.provider_resource_id}")
        return phone

    async def test_byoc_sip(self, phone_number_id: UUID, workspace_id: UUID) -> SipTestResult | None:
        # Caveat: result reflects Voximplant's *cached* registration state,
        # not live SIP-server health. See VoximplantNumberManager.test_byoc_sip.
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone or phone.source != PhoneNumberSourceEnum.BYOC_SIP:
            return None
        if not phone.sip_provider_resource_id:
            return SipTestResult(succeeded=False, reason="trunk has not been attached yet")

        manager = self._resolve_manager(phone.phone_number)
        result = await manager.test_byoc_sip(AttachedSipTrunk(provider_resource_id=phone.sip_provider_resource_id))

        phone.last_test_at = utcnow()
        phone.last_test_result = {
            "succeeded": result.succeeded,
            "reason": result.reason,
            "latency_ms": result.latency_ms,
        }
        await self.db.commit()
        return result

    async def retry_attach_byoc_sip(self, phone_number_id: UUID, workspace_id: UUID) -> PhoneNumber | None:
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone or phone.source != PhoneNumberSourceEnum.BYOC_SIP:
            return None
        if not phone.sip_uri or not phone.sip_transport:
            return None  # incomplete row — nothing to retry

        # Decrypt the stored password (if any) so we can hand a real
        # ``SipTrunkSpec`` to the manager.
        sip_password: str | None = None
        if phone.sip_password_ciphertext is not None and phone.sip_password_version is not None:
            sip_password = self.crypto.decrypt_string(phone.sip_password_ciphertext, phone.sip_password_version)

        # Detach any prior registration to avoid orphan trunks on the
        # provider side. Idempotent per the manager contract.
        if phone.sip_provider_resource_id:
            try:
                manager = self._resolve_manager(phone.phone_number)
                await manager.detach_byoc_sip(AttachedSipTrunk(provider_resource_id=phone.sip_provider_resource_id))
            except (NumberManagementError, UnsupportedCountryError) as e:
                # Same posture as ``delete_phone_number`` — log and continue.
                logger.warning(
                    f"BYOC SIP retry: detach of old registration {phone.sip_provider_resource_id} failed: {e}; proceeding with re-attach",
                )
            phone.sip_provider_resource_id = None

        phone.status = PhoneNumberStatusEnum.PROVISIONING
        phone.last_test_result = None  # clear stale diagnostic
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)

        spec = SipTrunkSpec(
            sip_uri=phone.sip_uri,
            transport=phone.sip_transport,
            e164_number=phone.phone_number,
            auth_username=phone.sip_username,
            auth_password=sip_password,
            register_required=phone.sip_register_required if phone.sip_register_required is not None else True,
            outbound_proxy=phone.sip_outbound_proxy,
        )

        try:
            manager = self._resolve_manager(phone.phone_number)
            attached = await manager.attach_byoc_sip(spec)
        except UnsupportedCountryError as e:
            await self._mark_failed(phone, reason=f"Unsupported country: {e}")
            return phone
        except (SipAuthenticationError, SipReachabilityError, NumberManagementError) as e:
            await self._mark_failed(phone, reason=str(e))
            return phone

        phone.sip_provider_resource_id = attached.provider_resource_id
        phone.status = PhoneNumberStatusEnum.ACTIVE
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)
        logger.info(f"BYOC SIP retry succeeded: phone={phone.id}, resource_id={attached.provider_resource_id}")
        return phone

    async def rotate_sip_password(
        self,
        phone_number_id: UUID,
        workspace_id: UUID,
        new_password: str,
    ) -> PhoneNumber | None:
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone or phone.source != PhoneNumberSourceEnum.BYOC_SIP:
            return None

        ciphertext, version = self.crypto.encrypt_string(new_password) if new_password else (None, None)
        phone.sip_password_ciphertext = ciphertext
        phone.sip_password_version = version
        await self.db.commit()
        logger.info(f"BYOC SIP password rotated for phone {phone.id}; re-attaching")
        return await self.retry_attach_byoc_sip(phone_number_id, workspace_id)

    async def delete_phone_number(self, phone_number_id: UUID, workspace_id: UUID) -> bool:
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone:
            return False

        if phone.status == PhoneNumberStatusEnum.PROVISIONING and phone.source in BILLABLE_RENTED_SOURCES:
            raise ValueError("provisioning_in_progress")

        if phone.source == PhoneNumberSourceEnum.BYOC_SIP and phone.sip_provider_resource_id:
            try:
                manager = self._resolve_manager(phone.phone_number)
                await manager.detach_byoc_sip(AttachedSipTrunk(provider_resource_id=phone.sip_provider_resource_id))
            except (NumberManagementError, UnsupportedCountryError) as e:
                logger.warning(
                    f"BYOC SIP detach failed for phone {phone.id} (resource_id={phone.sip_provider_resource_id}): {e}",
                )
        elif phone.source in BILLABLE_RENTED_SOURCES and phone.sip_provider_resource_id:
            try:
                rental_mgr = self._resolve_rental_manager(phone.country_code)
                await rental_mgr.deactivate(
                    AttachedRental(
                        provider_resource_id=phone.sip_provider_resource_id,
                        e164_number=phone.phone_number,
                        monthly_fee_minor=phone.monthly_fee_minor,
                    )
                )
            except (NumberManagementError, UnsupportedCountryError) as e:
                logger.warning(
                    f"Rental deactivate failed for phone {phone.id} (resource_id={phone.sip_provider_resource_id}): {e}",
                )

        await self.db.delete(phone)
        await self.db.commit()
        logger.info(f"Deleted phone number {phone.id}")
        return True

    async def check_phone_number_exists(self, phone_number: str) -> bool:
        result = await self.db.execute(select(PhoneNumber).where(PhoneNumber.phone_number == phone_number))
        return result.scalar_one_or_none() is not None

    async def get_available_phone_for_workspace(
        self,
        workspace_id: UUID,
    ) -> tuple[PhoneNumber | None, PhoneUnavailableReasonEnum | None]:
        result = await self.db.execute(
            select(PhoneNumber).where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                PhoneNumber.source != PhoneNumberSourceEnum.BYOC_FORWARDING,
            )
        )
        phone = result.scalars().first()
        if phone is None:
            return None, PhoneUnavailableReasonEnum.NO_PHONES_CONFIGURED
        return phone, None

    def _resolve_manager(self, e164_phone_number: str) -> TelephonyNumberManager:
        return self._number_manager_factory(e164_phone_number)

    def _resolve_rental_manager(self, country_code: str | None) -> RentablePhoneNumberManager:
        return self._rental_manager_factory(country_code)

    async def _mark_failed(self, phone: PhoneNumber, reason: str) -> None:
        phone.status = PhoneNumberStatusEnum.FAILED
        phone.last_test_at = utcnow()
        phone.last_test_result = {"succeeded": False, "reason": reason}
        await self.db.commit()
        await publish_phone_status_changed(phone.workspace_id, phone.id, phone.status)
        logger.warning(f"BYOC SIP attach failed for phone {phone.id}: {reason}")

    async def list_rental_catalog(self, country_code: str) -> RentalCatalog:
        cache_key = f"phone:rental:catalog:{country_code}"
        cached = await _cache_load_catalog(cache_key)
        if cached is not None:
            return cached
        manager = self._resolve_rental_manager(country_code)
        catalog = await manager.list_catalog(country_code)
        await _cache_store_catalog(cache_key, catalog)
        return catalog

    async def list_rental_regions(self, country_code: str, category_name: str) -> list[RentalRegion]:
        cache_key = f"phone:rental:regions:{country_code}:{category_name}"
        cached = await _cache_load_regions(cache_key)
        if cached is not None:
            return cached
        manager = self._resolve_rental_manager(country_code)
        regions = await manager.list_regions(country_code, category_name)
        await _cache_store_regions(cache_key, regions)
        return regions

    async def quote_rental(
        self,
        country_code: str,
        category_name: str,
        region_id: str,
        number_code: str | None = None,
    ) -> RentalQuote:
        regions = await self.list_rental_regions(country_code, category_name)
        if not any(r.region_id == region_id for r in regions):
            raise ValueError(f"Region {region_id!r} not found in catalog for category {category_name!r}")
        manager = self._resolve_rental_manager(country_code)
        spec = RentalAttachSpec(
            country_code=country_code,
            category_name=category_name,
            region_id=region_id,
            number_code=number_code,
        )
        return await manager.quote(spec)

    async def list_available_numbers(
        self,
        country_code: str,
        category_name: str,
        region_id: str,
        limit: int = 20,
    ) -> list[AvailableNumber]:
        regions = await self.list_rental_regions(country_code, category_name)
        if not any(r.region_id == region_id for r in regions):
            raise ValueError(f"Region {region_id!r} not found in catalog for category {category_name!r}")
        manager = self._resolve_rental_manager(country_code)
        spec = RentalAttachSpec(country_code=country_code, category_name=category_name, region_id=region_id)
        return await manager.list_available(spec, limit=limit)

    async def rent_phone_number(self, data: PhoneNumberRentalRequest, workspace_id: UUID) -> PhoneNumber:
        return await self._attach_and_bill_rented_number(
            workspace_id=workspace_id,
            country_code=data.country_code,
            category_name=data.category_name,
            region_id=data.region_id,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            assistant_id=data.assistant_id,
            friendly_name=data.friendly_name,
            capabilities=data.capabilities.model_dump(),
            marketed_number=None,
            number_code=data.number_code,
        )

    async def attach_byoc_forwarding(self, data: ByocForwardingCreate, workspace_id: UUID) -> PhoneNumber:
        return await self._attach_and_bill_rented_number(
            workspace_id=workspace_id,
            country_code=data.country_code,
            category_name=data.category_name,
            region_id=data.region_id,
            source=PhoneNumberSourceEnum.BYOC_FORWARDING,
            assistant_id=data.assistant_id,
            friendly_name=data.friendly_name,
            capabilities={"voice": True, "sms": False},
            marketed_number=data.marketed_number,
        )

    async def _attach_and_bill_rented_number(
        self,
        workspace_id: UUID,
        country_code: str,
        category_name: str,
        region_id: str,
        source: PhoneNumberSourceEnum,
        assistant_id: UUID | None,
        friendly_name: str | None,
        capabilities: dict,
        marketed_number: str | None,
        number_code: str | None = None,
    ) -> PhoneNumber:
        ok, reason = await can_workspace_rent_phones(workspace_id)
        if not ok:
            raise PermissionError(reason)

        provider, cost_source = rental_provider_for(country_code)
        quote = await self.quote_rental(country_code, category_name, region_id, number_code=number_code)
        expected_monthly = quote.monthly_fee_minor
        expected_setup = quote.setup_fee_minor
        expected_total = expected_monthly + expected_setup

        # PHASE 1 — Reserve (atomic, local DB; no HTTP).
        phone_id = uuid4()
        sub_result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = sub_result.scalar_one_or_none()
        if subscription is None:
            raise PermissionError("No subscription found for workspace")
        if subscription.credit_balance < expected_total:
            raise InsufficientBalanceError(required_minor=expected_total, available_minor=subscription.credit_balance)

        subscription.credit_balance -= expected_total
        subscription.period_debit_minor += expected_total
        self.db.add(
            CostEvent(
                workspace_id=workspace_id,
                category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                amount_minor=expected_total,
                currency=CurrencyEnum.RUB,
                source=cost_source,
                detail={
                    "phone_id": str(phone_id),
                    "source": source.value,
                    "category": category_name,
                    "region_id": region_id,
                    "monthly_fee_minor": expected_monthly,
                    "setup_fee_minor": expected_setup,
                    "reason": "rental_attach_provisional",
                },
            )
        )
        phone = PhoneNumber(
            id=phone_id,
            phone_number=f"P-{phone_id.hex[:18]}",
            workspace_id=workspace_id,
            assistant_id=assistant_id,
            friendly_name=friendly_name,
            provider=provider,
            capabilities=capabilities,
            source=source,
            status=PhoneNumberStatusEnum.PROVISIONING,
            country_code=country_code,
            marketed_number=marketed_number,
            monthly_fee_minor=expected_monthly,
        )
        self.db.add(phone)
        await self.db.commit()
        # ``self.db`` connection is now back in the pool — Phase 2's HTTP call
        # holds no DB resources.

        # PHASE 2 — Attach (HTTP only).
        manager = self._resolve_rental_manager(country_code)
        spec = RentalAttachSpec(
            country_code=country_code,
            category_name=category_name,
            region_id=region_id,
            number_code=number_code,
        )
        try:
            attached = await manager.attach(spec)
        except Exception:
            await self._compensate_provisional_attach(phone_id, workspace_id, expected_total, cost_source)
            raise

        # PHASE 3 — Finalize (atomic, local DB).
        now = utcnow()
        phone_result = await self.db.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update())
        finalized_phone = phone_result.scalar_one_or_none()
        if finalized_phone is None:
            try:
                await manager.deactivate(attached)
            except (NumberManagementError, UnsupportedCountryError) as e:
                logger.warning(f"Failed to release orphan Voximplant number after reconcile race: {e}")
            raise RuntimeError(f"Phone reservation {phone_id} was reconciled away before finalize")

        finalized_phone.phone_number = attached.e164_number
        finalized_phone.sip_provider_resource_id = attached.provider_resource_id
        finalized_phone.status = PhoneNumberStatusEnum.ACTIVE
        finalized_phone.monthly_fee_minor = attached.monthly_fee_minor
        finalized_phone.last_charged_at = now
        finalized_phone.next_charged_at = now + timedelta(days=30)

        # Voximplant's quoted price can drift from our cached catalog. Adjust.
        actual_total = attached.monthly_fee_minor + attached.setup_fee_minor
        fee_delta = actual_total - expected_total
        if fee_delta != 0:
            sub_result = await self.db.execute(
                select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
            )
            subscription = sub_result.scalar_one_or_none()
            if subscription is not None:
                # Negative ``fee_delta`` = Voximplant charged less; subtraction
                # of a negative is a refund. Positive = we owe more.
                subscription.credit_balance -= fee_delta
                subscription.period_debit_minor += fee_delta
                self.db.add(
                    CostEvent(
                        workspace_id=workspace_id,
                        category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                        amount_minor=fee_delta,
                        currency=CurrencyEnum.RUB,
                        source=cost_source,
                        detail={
                            "phone_id": str(phone_id),
                            "reason": "rental_attach_fee_delta",
                            "expected_minor": expected_total,
                            "actual_minor": actual_total,
                        },
                    )
                )

        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone_id, finalized_phone.status)
        logger.info(f"Attached {source.value} phone {finalized_phone.id} for workspace {workspace_id}")
        return finalized_phone

    async def _compensate_provisional_attach(
        self,
        phone_id: UUID,
        workspace_id: UUID,
        refund_minor: int,
        cost_source: str,
    ) -> None:
        phone_result = await self.db.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update())
        phone = phone_result.scalar_one_or_none()
        if phone is None or phone.status != PhoneNumberStatusEnum.PROVISIONING:
            return  # already compensated or finalized

        sub_result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = sub_result.scalar_one_or_none()
        if subscription is not None:
            subscription.credit_balance += refund_minor
            subscription.period_debit_minor -= refund_minor
            self.db.add(
                CostEvent(
                    workspace_id=workspace_id,
                    category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                    amount_minor=-refund_minor,
                    currency=CurrencyEnum.RUB,
                    source=cost_source,
                    detail={"phone_id": str(phone_id), "reason": "rental_attach_compensation"},
                )
            )

        await self.db.delete(phone)
        await self.db.commit()
        logger.info(f"Compensated provisional attach for phone {phone_id} (refunded {refund_minor} kopecks)")

    async def revive_suspended_phones(self, workspace_id: UUID) -> int:
        sub_result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = sub_result.scalar_one_or_none()
        if subscription is None:
            return 0

        suspended_result = await self.db.execute(
            select(PhoneNumber)
            .where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source.in_([PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING]),
                PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
            )
            .with_for_update()
        )
        suspended = list(suspended_result.scalars().all())
        if not suspended:
            return 0

        now = utcnow()
        revived = 0
        for phone in suspended:
            fee = phone.monthly_fee_minor
            if subscription.credit_balance < fee:
                # Wallet still doesn't cover this phone's fee; the next
                # credit triggers another revive attempt.
                continue
            subscription.credit_balance -= fee
            subscription.period_debit_minor += fee
            self.db.add(
                CostEvent(
                    workspace_id=workspace_id,
                    category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                    amount_minor=fee,
                    currency=CurrencyEnum.RUB,
                    source=rental_provider_for(phone.country_code).cost_source,
                    detail={"phone_id": str(phone.id), "reason": "revive_after_credit"},
                )
            )
            phone.status = PhoneNumberStatusEnum.ACTIVE
            phone.suspended_until = None
            phone.last_charged_at = now
            phone.next_charged_at = now + timedelta(days=30)
            revived += 1

        await self.db.commit()
        if revived > 0:
            for phone in suspended:
                if phone.status == PhoneNumberStatusEnum.ACTIVE:
                    await publish_phone_status_changed(workspace_id, phone.id, phone.status)
            logger.info(f"Revived {revived} suspended phone(s) for workspace {workspace_id}")
        return revived

    async def release_workspace_rented_phones(self, workspace_id: UUID) -> int:
        billable_sources = [
            PhoneNumberSourceEnum.PROVIDER_RENTED,
            PhoneNumberSourceEnum.BYOC_FORWARDING,
        ]
        result = await self.db.execute(
            select(PhoneNumber).where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source.in_(billable_sources),
                PhoneNumber.status.in_(
                    [
                        PhoneNumberStatusEnum.ACTIVE,
                        PhoneNumberStatusEnum.SUSPENDED,
                        PhoneNumberStatusEnum.PROVISIONING,
                    ]
                ),
            )
        )
        phones = list(result.scalars().all())
        released_phones: list[PhoneNumber] = []
        for phone in phones:
            if not phone.sip_provider_resource_id:
                phone.status = PhoneNumberStatusEnum.RELEASED
                phone.released_at = utcnow()
                released_phones.append(phone)
                continue
            try:
                manager = self._resolve_rental_manager(phone.country_code)
                await manager.deactivate(
                    AttachedRental(
                        provider_resource_id=phone.sip_provider_resource_id,
                        e164_number=phone.phone_number,
                        monthly_fee_minor=phone.monthly_fee_minor,
                    )
                )
            except (NumberManagementError, UnsupportedCountryError) as e:
                logger.warning(f"Subscription-cancel release failed for phone {phone.id}: {e}")
                continue
            phone.status = PhoneNumberStatusEnum.RELEASED
            phone.released_at = utcnow()
            released_phones.append(phone)
        await self.db.commit()
        for phone in released_phones:
            await publish_phone_status_changed(workspace_id, phone.id, phone.status)
        return len(released_phones)


CATALOG_TTL_SECONDS = 3600


async def _cache_load_catalog(key: str) -> RentalCatalog | None:
    try:
        async with redis_context() as redis:
            raw = await redis.get(key)
    except Exception as e:
        logger.warning(f"Catalog cache read failed ({e}); falling back to upstream")
        return None
    if raw is None:
        return None
    try:
        data = orjson.loads(raw)
        return RentalCatalog(
            country_code=data["country_code"],
            categories=[RentalCategory(**c) for c in data["categories"]],
        )
    except Exception as e:
        logger.warning(f"Catalog cache decode failed ({e}); refetching")
        return None


async def _cache_store_catalog(key: str, catalog: RentalCatalog) -> None:
    try:
        payload = orjson.dumps(asdict(catalog))
        async with redis_context() as redis:
            await redis.set(key, payload, ex=CATALOG_TTL_SECONDS)
    except Exception as e:
        logger.warning(f"Catalog cache write failed ({e}); continuing without cache")


async def _cache_load_regions(key: str):
    try:
        async with redis_context() as redis:
            raw = await redis.get(key)
    except Exception as e:
        logger.warning(f"Regions cache read failed ({e}); falling back to upstream")
        return None
    if raw is None:
        return None
    try:
        data = orjson.loads(raw)
        return [RentalRegion(**r) for r in data]
    except Exception as e:
        logger.warning(f"Regions cache decode failed ({e}); refetching")
        return None


async def _cache_store_regions(key: str, regions: list) -> None:
    try:
        payload = orjson.dumps([asdict(r) for r in regions])
        async with redis_context() as redis:
            await redis.set(key, payload, ex=CATALOG_TTL_SECONDS)
    except Exception as e:
        logger.warning(f"Regions cache write failed ({e}); continuing without cache")


def _country_code_for(e164_phone_number: str) -> str | None:
    if e164_phone_number.startswith("+7"):
        return "RU"
    return None


def _spec_from_request(data: ByocSipCreate) -> SipTrunkSpec:
    return SipTrunkSpec(
        sip_uri=data.sip_uri,
        transport=data.sip_transport,
        e164_number=data.phone_number,
        auth_username=data.sip_username,
        auth_password=data.sip_password,
        register_required=data.sip_register_required,
        outbound_proxy=data.sip_outbound_proxy,
    )


async def get_phone_number_service(db: AsyncSession = Depends(get_db)) -> PhoneNumberService:
    return PhoneNumberService(db)
