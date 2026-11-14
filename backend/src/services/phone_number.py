import logging
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import NoReturn
from uuid import UUID, uuid4

import orjson
from aiohttp import ClientConnectionError, ClientPayloadError
from fastapi import Depends
from google.protobuf.message import DecodeError
from livekit import api
from livekit.api.twirp_client import TwirpError
from sqlalchemy import Select, delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, CostCategoryEnum
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import (
    BILLABLE_RENTED_SOURCES,
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    PhoneUnavailableReasonEnum,
    SipTransportEnum,
    TelephonyProviderEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import (
    TRANSPORT_MAP,
    LiveKitSipTrunkManager,
    parse_sip_address,
)
from src.infrastructure.db import get_db, lock_and_refresh, lock_row_keys, lock_rows_skipping_locked, lock_shared_rows
from src.infrastructure.numbers.factory import get_rental_manager, rental_cost_source_for
from src.infrastructure.redis import redis_context
from src.infrastructure.tenancy import CROSS_WORKSPACE
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.balance_entry import BalanceEntry
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.cost_event import CostEvent
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.usage_cycle import SubscriptionUsageCycle
from src.models.workspace import Workspace
from src.schemas.phone_number import (
    ByocForwardingCreate,
    ByocSipCreate,
    PhoneNumberRentalRequest,
    PhoneNumberUpdate,
)
from src.services.billing import (
    rental_admission,
    rental_fulfilment_allowed,
    rental_renewal_allowed,
    workspace_subscription,
)
from src.services.compliance import (
    ActiveCallsPreventDeletion,
    defer_external_deletion,
    revoke_sip_object,
    stage_sip_revocations,
)
from src.services.cost_tracking import record_rental_cost
from src.services.financial_lock import lock_workspace_subscription
from src.services.financial_retention import refresh_archive_obligations
from src.services.ledger import apply_balance_delta, apply_cycle_balance_delta
from src.services.live import publish_phone_status_changed
from src.services.numbers import (
    SECURE_SIP_SCHEME,
    AttachedRental,
    AvailableNumber,
    InboundAssignmentUnavailable,
    InsufficientBalanceError,
    NumberManagementError,
    PhoneNumberAlreadyRegistered,
    PhoneNumberProvisioningError,
    PlatformNumberProtectedError,
    RentablePhoneNumberManager,
    RentalAcquiredUnrouted,
    RentalAttachSpec,
    RentalCatalog,
    RentalCategory,
    RentalQuote,
    RentalRegion,
    RentalRegionNotFoundError,
    SipInventoryUnavailable,
    SipRouteChangedError,
    SipTestResult,
    UnsupportedCountryError,
    sip_transport_conflicts,
    supports_inbound_calls,
)
from src.services.phone_number_state import set_phone_status
from src.services.rental_period import start_rental_month
from src.utils.db_utils import paginate
from src.utils.phone_geo import country_for_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PHONE_POOL_MIN_AGE_DAYS = 7


def outbound_phones(workspace_id: UUID):
    return select(PhoneNumber).where(
        PhoneNumber.workspace_id == workspace_id,
        PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
        or_(
            PhoneNumber.source == PhoneNumberSourceEnum.PROVIDER_RENTED,
            (PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP)
            & PhoneNumber.sip_provider_resource_id.is_not(None)
            & (
                (PhoneNumber.sip_transport == SipTransportEnum.TLS)
                | (
                    PhoneNumber.sip_uri.collate("pg_unicode_fast").regexp_match(SECURE_SIP_SCHEME.pattern)
                    | PhoneNumber.sip_outbound_proxy.collate("pg_unicode_fast").regexp_match(SECURE_SIP_SCHEME.pattern)
                ).is_not(True)
            ),
        ),
    )


def releasable_phones(workspace_id: UUID):
    return (
        select(PhoneNumber)
        .where(
            PhoneNumber.workspace_id == workspace_id,
            PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
            PhoneNumber.status.in_([PhoneNumberStatusEnum.ACTIVE, PhoneNumberStatusEnum.SUSPENDED]),
        )
        .order_by(PhoneNumber.id)
    )


def is_platform_number(phone_number: str | None) -> bool:
    platform = CONFIG.PLATFORM_CALLER_ID.lstrip("+")
    return bool(platform) and str(phone_number or "").lstrip("+") == platform


async def publish_phone_statuses(workspace_id: UUID, phones: list[PhoneNumber]) -> None:
    for phone in phones:
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)


class PhoneNumberService:
    def __init__(
        self,
        db: AsyncSession,
        rental_manager_factory: type | None = None,
        crypto: IntegrationCrypto | None = None,
        sip_trunk_manager: LiveKitSipTrunkManager | None = None,
    ):
        self.db = db
        self._rental_manager_factory = rental_manager_factory or get_rental_manager
        self._crypto = crypto
        self._sip_trunk_manager = sip_trunk_manager or LiveKitSipTrunkManager()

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
                PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
            )
        )
        return result.scalar_one_or_none()

    async def get_inbound_phone(self, destination: str) -> PhoneNumber | None:
        owner = select(PhoneNumber.workspace_id).where(PhoneNumber.phone_number == destination).scalar_subquery()
        workspace_id = (
            await lock_row_keys(self.db, select(Workspace.id).where(Workspace.id == owner))
        ).scalar_one_or_none()
        if workspace_id is None:
            return None
        return (
            await lock_shared_rows(
                self.db,
                select(PhoneNumber).where(
                    PhoneNumber.phone_number == destination,
                    PhoneNumber.workspace_id == workspace_id,
                ),
            )
        ).scalar_one_or_none()

    async def list_phone_numbers(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[PhoneNumber], int]:
        query = (
            select(PhoneNumber)
            .where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
            )
            .order_by(PhoneNumber.created_at.desc())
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
        if data.assistant_id is not None and not supports_inbound_calls(
            phone.source,
            phone.sip_uri,
            phone.sip_inbound_trunk_id,
        ):
            raise InboundAssignmentUnavailable()
        if update_data.get("capabilities") is None:
            update_data.pop("capabilities", None)
        for key, value in update_data.items():
            setattr(phone, key, value)

        await self.db.commit()
        logger.info(f"Updated phone number {phone.id}")
        return phone

    async def attach_byoc_sip(self, data: ByocSipCreate, workspace_id: UUID) -> PhoneNumber:
        ciphertext, version = self.crypto.encrypt_string(data.sip_password) if data.sip_password else (None, None)
        phone = await self.db.scalar(
            insert(PhoneNumber)
            .values(
                phone_number=data.phone_number,
                workspace_id=workspace_id,
                friendly_name=data.friendly_name,
                provider=TelephonyProviderEnum.LIVEKIT,
                capabilities=data.capabilities.model_dump(),
                source=PhoneNumberSourceEnum.BYOC_SIP,
                status=PhoneNumberStatusEnum.PROVISIONING,
                country_code=_country_code_for(data.phone_number),
                sip_uri=data.sip_uri,
                sip_username=data.sip_username,
                sip_password_ciphertext=ciphertext,
                sip_password_version=version,
                sip_transport=data.sip_transport,
                sip_outbound_proxy=data.sip_outbound_proxy,
            )
            .on_conflict_do_nothing(index_elements=[PhoneNumber.phone_number])
            .returning(PhoneNumber)
        )
        if phone is None:
            raise PhoneNumberAlreadyRegistered(data.phone_number)
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)
        logger.info(f"BYOC SIP provisioning: phone={phone.id}")

        await self._provision_byoc_trunks(phone, workspace_id, password=data.sip_password, inbound=None, outbound=None)
        return phone

    async def _provision_byoc_trunks(
        self,
        phone: PhoneNumber,
        workspace_id: UUID,
        password: str | None,
        inbound: api.SIPInboundTrunkInfo | None,
        outbound: api.SIPOutboundTrunkInfo | None,
    ) -> None:
        if not phone.sip_uri or not phone.sip_transport:
            await self._mark_failed(phone, "Неполные параметры SIP-транка")
            return

        mgr = self._sip_trunk_manager
        outbound_id = phone.sip_provider_resource_id
        inbound_id = phone.sip_inbound_trunk_id
        dispatch_id = phone.sip_dispatch_rule_id
        created_outbound: str | None = None
        created_rule: str | None = None
        try:
            if outbound is None:
                outbound_id = await mgr.create_outbound_trunk(
                    name=f"byoc-out-{phone.id}",
                    address=parse_sip_address(phone.sip_outbound_proxy or phone.sip_uri),
                    transport=phone.sip_transport,
                    numbers=[phone.phone_number],
                    username=phone.sip_username,
                    password=password,
                )
                created_outbound = outbound_id
            elif outbound.auth_password != (password or ""):
                await mgr.update_outbound_credentials(outbound, password or "")

            if inbound is not None and inbound.auth_username and inbound.auth_password != (password or ""):
                await mgr.update_inbound_credentials(inbound, password or "")

            if inbound is not None and (
                not dispatch_id or not await mgr.dispatch_rule_matches(dispatch_id, inbound_id)
            ):
                rule_name = f"byoc-dispatch-{phone.id}"
                if not dispatch_id or not await mgr.update_dispatch_rule(dispatch_id, rule_name, inbound_id):
                    dispatch_id = await mgr.create_dispatch_rule(rule_name, inbound_id)
                    created_rule = dispatch_id
        except Exception:
            logger.exception(f"BYOC SIP provisioning failed for phone {phone.id}")
            await self._revoke_sip_objects(phone, created_outbound, None, created_rule)
            await self._mark_failed(phone, "Не удалось настроить SIP-транк в LiveKit")
            return

        locked = (
            await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone.id))
        ).scalar_one_or_none()
        if locked is None or locked.status != PhoneNumberStatusEnum.PROVISIONING:
            await self.db.commit()
            await self._revoke_sip_objects(phone, created_outbound, None, created_rule)
            return

        if password != self._sip_password(locked):
            ciphertext, version = self.crypto.encrypt_string(password) if password else (None, None)
            locked.sip_password_ciphertext = ciphertext
            locked.sip_password_version = version
        locked.sip_provider_resource_id = outbound_id
        locked.sip_inbound_trunk_id = inbound_id
        locked.sip_dispatch_rule_id = dispatch_id
        set_phone_status(locked, PhoneNumberStatusEnum.ACTIVE, "номер подключён")
        locked.last_test_result = None
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, locked.status)
        logger.info(f"BYOC SIP active: phone={phone.id} out={outbound_id} in={inbound_id} dispatch={dispatch_id}")

    def _matches_outbound(self, phone: PhoneNumber, trunk: api.SIPOutboundTrunkInfo) -> bool:
        return (
            trunk.name == f"byoc-out-{phone.id}"
            and list(trunk.numbers) == [phone.phone_number]
            and trunk.address == parse_sip_address(phone.sip_outbound_proxy or phone.sip_uri or "")
            and trunk.transport == TRANSPORT_MAP[phone.sip_transport]
            and not sip_transport_conflicts(phone.sip_uri, phone.sip_outbound_proxy, phone.sip_transport)
            and trunk.auth_username == (phone.sip_username or "")
        )

    def _sip_password(self, phone: PhoneNumber) -> str | None:
        if phone.sip_password_ciphertext is None or phone.sip_password_version is None:
            return None
        return self.crypto.decrypt_string(phone.sip_password_ciphertext, phone.sip_password_version)

    async def _mark_failed(self, phone: PhoneNumber, reason: str) -> None:
        phone = (
            await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone.id))
        ).scalar_one_or_none()
        if phone is None or phone.status != PhoneNumberStatusEnum.PROVISIONING:
            await self.db.commit()
            return
        set_phone_status(phone, PhoneNumberStatusEnum.FAILED, "подключение не удалось")
        phone.last_test_at = utcnow()
        phone.last_test_result = {"succeeded": False, "reason": reason}
        await self.db.commit()
        await publish_phone_status_changed(phone.workspace_id, phone.id, phone.status)
        logger.info(f"BYOC SIP failed: phone={phone.id} reason={reason}")

    async def _revoke_sip_objects(
        self,
        phone: PhoneNumber,
        outbound: str | None,
        inbound: str | None,
        rule: str | None,
    ) -> None:
        resources = await stage_sip_revocations(
            self.db,
            phone.workspace_id,
            phone.id,
            phone.phone_number,
            outbound,
            inbound,
            rule,
            phone.sip_inbound_trunk_id,
        )
        await self.db.commit()
        revoked = []
        for kind, reference in resources:
            try:
                removed = await revoke_sip_object(self._sip_trunk_manager, kind, reference)
            except Exception:
                logger.exception(f"SIP cleanup deferred for phone {phone.id}")
                continue
            if removed:
                revoked.append((kind, reference))
        if revoked:
            await self.db.execute(
                delete(PendingExternalDeletion).where(
                    tuple_(PendingExternalDeletion.kind, PendingExternalDeletion.reference).in_(revoked)
                )
            )
            await self.db.commit()

    async def test_byoc_sip(self, phone_number_id: UUID, workspace_id: UUID) -> SipTestResult | None:
        phone = await self.get_phone_number_by_id(phone_number_id, workspace_id)
        if not phone or phone.source != PhoneNumberSourceEnum.BYOC_SIP or not phone.sip_uri:
            return None

        if phone.status != PhoneNumberStatusEnum.ACTIVE:
            return SipTestResult(False, (phone.last_test_result or {}).get("reason") or "Номер не подключён")
        observed = phone.updated_at
        await self.db.commit()
        try:
            trunk = (
                await self._sip_trunk_manager.get_outbound_trunk(phone.sip_provider_resource_id)
                if phone.sip_provider_resource_id
                else None
            )
            ready = (
                trunk is not None
                and self._matches_outbound(phone, trunk)
                and trunk.auth_password == (self._sip_password(phone) or "")
            )
        except Exception:
            logger.exception(f"Failed to inspect outbound SIP configuration for phone {phone.id}")
            ready = False
        reason = (
            "Настройки исходящего номера проверены. Связь можно проверить звонком через этот номер"
            if ready
            else "Не удалось подтвердить настройки исходящего номера"
        )
        result = SipTestResult(succeeded=ready, reason=reason)
        phone = (
            await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_number_id))
        ).scalar_one_or_none()
        if phone is None:
            return None
        if phone.updated_at != observed:
            await self.db.commit()
            return SipTestResult(False, "Настройки номера изменились. Повторите проверку")
        phone.last_test_at = utcnow()
        phone.last_test_result = {"succeeded": result.succeeded, "reason": result.reason}
        await self.db.commit()
        return result

    async def retry_attach_byoc_sip(self, phone_number_id: UUID, workspace_id: UUID) -> PhoneNumber | None:
        return await self._reconnect_byoc_sip(phone_number_id, workspace_id, None)

    async def _reconnect_byoc_sip(
        self,
        phone_number_id: UUID,
        workspace_id: UUID,
        new_password: str | None,
    ) -> PhoneNumber | None:
        query = (
            select(PhoneNumber)
            .where(
                PhoneNumber.id == phone_number_id,
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
            )
            .execution_options(populate_existing=True)
        )
        phone = (await self.db.execute(query)).scalar_one_or_none()
        if phone is None or not phone.sip_uri or not phone.sip_transport:
            return None
        if phone.status == PhoneNumberStatusEnum.PROVISIONING:
            if new_password is not None:
                raise PhoneNumberProvisioningError()
            return phone
        revocations = select(PendingExternalDeletion.id).where(
            PendingExternalDeletion.workspace_id == workspace_id,
            PendingExternalDeletion.kind.in_(
                (ExternalObjectKindEnum.SIP_TRUNK, ExternalObjectKindEnum.SIP_DISPATCH_RULE)
            ),
            PendingExternalDeletion.reference.startswith(f"{phone.id}/"),
        )
        if await self.db.scalar(select(revocations.exists())):
            raise PhoneNumberProvisioningError()
        observed = phone.updated_at
        await self.db.commit()
        mgr = self._sip_trunk_manager
        inbound_id, outbound_id, rule_id = (
            phone.sip_inbound_trunk_id,
            phone.sip_provider_resource_id,
            phone.sip_dispatch_rule_id,
        )
        try:
            inbound = await mgr.get_inbound_trunk(inbound_id) if inbound_id else None
            if (inbound_id or rule_id) and inbound is None:
                raise SipRouteChangedError()
            rule = await mgr.get_individual_dispatch_rule(rule_id) if rule_id else None
            if rule is None and inbound is not None:
                rule = await mgr.find_dispatch_rule(f"byoc-dispatch-{phone.id}", inbound_id)
                rule_id = rule.sip_dispatch_rule_id if rule else None
            outbound = await mgr.get_outbound_trunk(outbound_id) if outbound_id else None
            if outbound is None:
                outbound = await mgr.find_outbound_trunk(phone.id, phone.phone_number)
                outbound_id = outbound.sip_trunk_id if outbound else None
        except TwirpError as exc:
            if exc.status < 500 and exc.status not in (408, 429):
                raise
            raise SipInventoryUnavailable() from exc
        except (TimeoutError, ClientConnectionError, ClientPayloadError, DecodeError) as exc:
            raise SipInventoryUnavailable() from exc
        stored = self._sip_password(phone)
        password = stored if new_password is None else new_password or None
        managed_passwords = {stored or "", password or ""}
        if outbound and (
            not self._matches_outbound(phone, outbound) or outbound.auth_password not in managed_passwords
        ):
            raise SipRouteChangedError()
        if inbound and (
            inbound.name != f"byoc-in-{phone.id}"
            or list(inbound.numbers) != [phone.phone_number]
            or inbound.allowed_addresses
            or inbound.auth_username != (phone.sip_username or "")
            or (bool(inbound.auth_username or inbound.auth_password) and inbound.auth_password not in managed_passwords)
        ):
            raise SipRouteChangedError()
        if rule is not None and (
            inbound is None or rule.name != f"byoc-dispatch-{phone.id}" or list(rule.trunk_ids) != [inbound_id]
        ):
            raise SipRouteChangedError()
        workspace = await lock_row_keys(self.db, select(Workspace.id).where(Workspace.id == workspace_id))
        if workspace.scalar_one_or_none() is None:
            return None
        phone = (await lock_and_refresh(self.db, query)).scalar_one_or_none()
        if phone is None:
            return None
        if phone.updated_at != observed or phone.status == PhoneNumberStatusEnum.PROVISIONING:
            raise PhoneNumberProvisioningError()
        if sip_transport_conflicts(phone.sip_uri, phone.sip_outbound_proxy, phone.sip_transport):
            raise SipRouteChangedError()
        phone.sip_inbound_trunk_id, phone.sip_provider_resource_id, phone.sip_dispatch_rule_id = (
            inbound_id,
            outbound_id,
            rule_id,
        )
        set_phone_status(phone, PhoneNumberStatusEnum.PROVISIONING, "переподключение номера")
        phone.last_test_result = None
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone.id, phone.status)

        await self._provision_byoc_trunks(phone, workspace_id, password, inbound, outbound)
        logger.info(f"BYOC SIP re-provisioned: phone={phone.id} status={phone.status}")
        return phone

    async def reconcile_byoc_dispatch_rule(self, phone_number_id: UUID) -> bool:
        phone = (
            await self.db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.id == phone_number_id,
                    PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                    PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                )
            )
        ).scalar_one_or_none()
        if phone is None or not phone.sip_inbound_trunk_id:
            return False
        inbound_trunk_id = phone.sip_inbound_trunk_id
        old_rule_id = phone.sip_dispatch_rule_id
        await self.db.commit()
        if old_rule_id and await self._sip_trunk_manager.dispatch_rule_matches(old_rule_id, inbound_trunk_id):
            return False

        phone = (
            await lock_and_refresh(
                self.db,
                select(PhoneNumber).where(
                    PhoneNumber.id == phone_number_id,
                    PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                    PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                ),
            )
        ).scalar_one_or_none()
        if phone is None or phone.sip_inbound_trunk_id != inbound_trunk_id or phone.sip_dispatch_rule_id != old_rule_id:
            await self.db.commit()
            return False

        rule_name = f"byoc-dispatch-{phone.id}"
        if old_rule_id and await self._sip_trunk_manager.update_dispatch_rule(
            old_rule_id,
            rule_name,
            inbound_trunk_id,
        ):
            await self.db.commit()
            logger.info(f"Reconciled BYOC dispatch rule for phone {phone.id} in place: {old_rule_id}")
            return True

        existing = await self._sip_trunk_manager.find_dispatch_rule(rule_name, inbound_trunk_id)
        if existing is None:
            new_rule_id = await self._sip_trunk_manager.create_dispatch_rule(rule_name, inbound_trunk_id)
        else:
            new_rule_id = existing.sip_dispatch_rule_id
            if not await self._sip_trunk_manager.update_dispatch_rule(new_rule_id, rule_name, inbound_trunk_id):
                raise SipRouteChangedError()
        phone.sip_dispatch_rule_id = new_rule_id
        await self.db.commit()
        logger.info(f"Reconciled BYOC dispatch rule for phone {phone.id}: {old_rule_id} -> {new_rule_id}")
        return True

    async def rotate_sip_password(
        self,
        phone_number_id: UUID,
        workspace_id: UUID,
        new_password: str,
    ) -> PhoneNumber | None:
        return await self._reconnect_byoc_sip(phone_number_id, workspace_id, new_password)

    def pool_rented_phone(self, phone: PhoneNumber) -> None:
        if is_platform_number(phone.phone_number):
            raise PlatformNumberProtectedError()
        phone.source = PhoneNumberSourceEnum.PROVIDER_RENTED
        set_phone_status(phone, PhoneNumberStatusEnum.POOLED, "номер возвращён в пул")
        phone.pooled_at = utcnow()
        phone.workspace_id = None
        phone.assistant_id = None
        phone.friendly_name = None
        phone.marketed_number = None
        phone.suspended_until = None
        phone.last_charged_at = None
        phone.next_charged_at = None
        phone.rental_reservation_id = None

    async def delete_phone_number(self, phone_number_id: UUID, workspace_id: UUID) -> bool:
        phone = (
            await lock_and_refresh(
                self.db,
                select(PhoneNumber).where(
                    PhoneNumber.id == phone_number_id,
                    PhoneNumber.workspace_id == workspace_id,
                    PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
                ),
            )
        ).scalar_one_or_none()
        if not phone:
            return False

        if is_platform_number(phone.phone_number):
            raise PlatformNumberProtectedError()

        if phone.status == PhoneNumberStatusEnum.PROVISIONING and phone.source in BILLABLE_RENTED_SOURCES:
            raise PhoneNumberProvisioningError()

        in_flight = select(Call.id).where(
            Call.phone_number_id == phone.id,
            Call.workspace_id == workspace_id,
            Call.status == CallStatusEnum.PROCESSING,
            (Call.direction == CallDirectionEnum.INCOMING) | Call.dial_claimed_at.is_not(None),
        )
        serving = select(CallSession.id).where(
            CallSession.phone_number_id == phone.id,
            CallSession.status == CallSessionStatusEnum.ACTIVE,
        )
        if await self.db.scalar(select(in_flight.exists() | serving.exists())):
            raise ActiveCallsPreventDeletion()

        if phone.source == PhoneNumberSourceEnum.PROVIDER_RENTED and phone.sip_provider_resource_id:
            self.pool_rented_phone(phone)
            await self.db.commit()
            await publish_phone_status_changed(workspace_id, phone.id, phone.status)
            logger.info(f"Pooled phone number {phone.id}")
            return True

        if phone.source in BILLABLE_RENTED_SOURCES:
            set_phone_status(phone, PhoneNumberStatusEnum.RELEASED, "номер отключён")
            phone.released_at = utcnow()
            await self.db.commit()
            await publish_phone_status_changed(workspace_id, phone.id, phone.status)
            logger.info(f"Released phone number {phone.id}")
            return True

        if phone.source == PhoneNumberSourceEnum.BYOC_SIP:
            if phone.status == PhoneNumberStatusEnum.PROVISIONING:
                raise PhoneNumberProvisioningError()
            if phone.sip_uri and not phone.sip_provider_resource_id:
                await defer_external_deletion(
                    self.db,
                    ExternalObjectKindEnum.SIP_OUTBOUND_ROUTE,
                    f"{phone.id}/{phone.phone_number}",
                    workspace_id,
                    NumberManagementError("SIP trunk revocation pending"),
                )
            await self.db.delete(phone)
            await self._revoke_sip_objects(
                phone,
                phone.sip_provider_resource_id,
                phone.sip_inbound_trunk_id,
                phone.sip_dispatch_rule_id,
            )
            return True

        await self.db.delete(phone)
        await self.db.commit()
        logger.info(f"Deleted phone number {phone.id}")
        return True

    async def get_available_phone_for_workspace(
        self,
        workspace_id: UUID,
        phone_number_id: UUID | None = None,
    ) -> tuple[PhoneNumber | None, PhoneUnavailableReasonEnum | None]:
        query = outbound_phones(workspace_id)
        if phone_number_id is not None:
            query = query.where(PhoneNumber.id == phone_number_id)
        result = await self.db.execute(query.order_by(PhoneNumber.created_at, PhoneNumber.id).limit(1))
        phone = result.scalars().first()
        if phone is None:
            return None, PhoneUnavailableReasonEnum.NO_PHONES_CONFIGURED
        return phone, None

    def _resolve_rental_manager(self, country_code: str | None) -> RentablePhoneNumberManager:
        return self._rental_manager_factory(country_code)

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
            raise RentalRegionNotFoundError()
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
            raise RentalRegionNotFoundError()
        manager = self._resolve_rental_manager(country_code)
        spec = RentalAttachSpec(country_code=country_code, category_name=category_name, region_id=region_id)
        provider_numbers = await manager.list_available(spec, limit=limit)
        pooled = await self._list_claimable_pooled_numbers(country_code)
        pooled_codes = {p.number_code for p in pooled}
        return pooled + [n for n in provider_numbers if n.number_code not in pooled_codes]

    def _pooled_eligible_query(self, country_code: str) -> Select:
        quarantine_cutoff = utcnow() - timedelta(days=PHONE_POOL_MIN_AGE_DAYS)
        return (
            select(PhoneNumber)
            .where(
                PhoneNumber.status == PhoneNumberStatusEnum.POOLED,
                PhoneNumber.country_code == country_code,
                PhoneNumber.sip_provider_resource_id.is_not(None),
                PhoneNumber.pooled_at.is_not(None),
                PhoneNumber.pooled_at <= quarantine_cutoff,
            )
            .order_by(PhoneNumber.pooled_at.asc())
            .execution_options(**{CROSS_WORKSPACE: True})
        )

    async def _list_claimable_pooled_numbers(self, country_code: str) -> list[AvailableNumber]:
        result = await self.db.execute(self._pooled_eligible_query(country_code))
        return [
            AvailableNumber(
                number_code=phone.sip_provider_resource_id,
                e164_number=phone.phone_number,
                monthly_fee_minor=phone.monthly_fee_minor,
                setup_fee_minor=0,
            )
            for phone in result.scalars().all()
            if not is_platform_number(phone.phone_number)
        ]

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
            number_code=data.number_code,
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
        admission_subscription = await workspace_subscription(workspace_id)
        can_claim, claim_reason = rental_admission(admission_subscription, new_rental=False)
        can_rent, rent_reason = rental_admission(admission_subscription, new_rental=True)
        if not can_claim:
            raise PermissionError(claim_reason)

        cost_source = rental_cost_source_for(country_code)

        claimed = await self._claim_pooled_number(
            workspace_id=workspace_id,
            country_code=country_code,
            source=source,
            assistant_id=assistant_id,
            friendly_name=friendly_name,
            capabilities=capabilities,
            marketed_number=marketed_number,
            number_code=number_code,
            cost_source=cost_source,
        )
        if claimed is not None:
            return claimed

        if not can_rent:
            raise PermissionError(rent_reason)

        quote = await self.quote_rental(country_code, category_name, region_id, number_code=number_code)
        expected_monthly = quote.monthly_fee_minor
        expected_setup = quote.setup_fee_minor
        expected_total = expected_monthly + expected_setup
        if expected_monthly <= 0:
            raise NumberManagementError(
                f"Оператор не вернул стоимость номера ({category_name}, {region_id}). Попробуйте другую категорию."
            )

        phone_id = uuid4()
        reservation_id = uuid4()
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        admitted, reason = rental_admission(subscription, new_rental=True)
        if not admitted:
            raise PermissionError(reason)
        if subscription.credit_balance < expected_total:
            raise InsufficientBalanceError(required_minor=expected_total, available_minor=subscription.credit_balance)

        await apply_balance_delta(
            self.db,
            subscription,
            -expected_total,
            BalanceReasonEnum.PHONE_RENTAL,
            {
                "workspace_id": str(workspace_id),
                "phone_id": str(phone_id),
                "rental_reservation_id": str(reservation_id),
            },
        )
        record_rental_cost(
            self.db,
            workspace_id,
            phone_id,
            expected_total,
            "rental_attach_provisional",
            cost_source,
            {
                "source": source.value,
                "category": category_name,
                "region_id": region_id,
                "monthly_fee_minor": expected_monthly,
                "setup_fee_minor": expected_setup,
            },
        )
        phone = PhoneNumber(
            id=phone_id,
            phone_number=f"P-{phone_id.hex[:18]}",
            workspace_id=workspace_id,
            assistant_id=assistant_id,
            friendly_name=friendly_name,
            provider=TelephonyProviderEnum.LIVEKIT,
            capabilities=capabilities,
            source=source,
            status=PhoneNumberStatusEnum.PROVISIONING,
            country_code=country_code,
            marketed_number=marketed_number,
            monthly_fee_minor=expected_monthly,
            rental_reservation_id=reservation_id,
        )
        self.db.add(phone)
        await self.db.commit()

        manager = self._resolve_rental_manager(country_code)
        spec = RentalAttachSpec(
            country_code=country_code,
            category_name=category_name,
            region_id=region_id,
            number_code=number_code,
        )
        try:
            attached = await manager.attach(spec)
        except RentalAcquiredUnrouted as error:
            await self._record_acquired_identity(phone_id, error.attached)
            await self._compensate_provisional_attach(phone_id, workspace_id, cost_source)
            raise
        except Exception:
            await self._compensate_provisional_attach(phone_id, workspace_id, cost_source)
            raise

        return await self._finalize_rental_attach(
            phone_id,
            workspace_id,
            attached,
            expected_monthly,
            expected_total,
            cost_source,
        )

    async def _finalize_rental_attach(
        self,
        phone_id: UUID,
        workspace_id: UUID,
        attached: AttachedRental,
        expected_monthly: int,
        expected_total: int,
        cost_source: str,
    ) -> PhoneNumber:
        now = utcnow()
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if subscription is None:
            await refresh_archive_obligations(self.db, workspace_id, now)
        phone_result = await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        finalized_phone = phone_result.scalar_one_or_none()
        if finalized_phone is not None and finalized_phone.sip_provider_resource_id == attached.provider_resource_id:
            if finalized_phone.workspace_id == workspace_id and finalized_phone.status == PhoneNumberStatusEnum.ACTIVE:
                return finalized_phone
            if finalized_phone.status == PhoneNumberStatusEnum.POOLED:
                raise PermissionError("Подключение номера отменено")
        if (
            finalized_phone is None
            or finalized_phone.workspace_id != workspace_id
            or finalized_phone.status != PhoneNumberStatusEnum.PROVISIONING
        ):
            await self._release_lost_reservation(attached, phone_id, workspace_id, expected_monthly, cost_source)

        finalized_phone.phone_number = attached.e164_number
        finalized_phone.sip_provider_resource_id = attached.provider_resource_id
        actual_monthly = attached.monthly_fee_minor if attached.monthly_fee_minor > 0 else expected_monthly
        if attached.monthly_fee_minor <= 0:
            logger.warning(
                f"Rental {attached.e164_number} attached with no monthly fee; holding the quoted {expected_monthly}"
            )
        finalized_phone.monthly_fee_minor = actual_monthly
        reservation = await self._rental_reservation(finalized_phone)

        actual_total = actual_monthly + attached.setup_fee_minor
        fee_delta = actual_total - expected_total
        if fee_delta != 0:
            record_rental_cost(
                self.db,
                workspace_id,
                phone_id,
                fee_delta,
                "rental_attach_fee_delta",
                cost_source,
                {"expected_minor": expected_total, "actual_minor": actual_total},
            )

        if reservation is None or not rental_fulfilment_allowed(subscription):
            await self.db.flush()
            await self._compensate_provisional_attach(phone_id, workspace_id, cost_source)
            if reservation is None:
                raise RuntimeError(f"Rental reservation evidence unavailable for phone {phone_id}")
            raise PermissionError("Подписка завершена. Подключение номера отменено")

        set_phone_status(finalized_phone, PhoneNumberStatusEnum.ACTIVE, "номер подключён")
        start_rental_month(finalized_phone, now)
        if fee_delta != 0:
            debit, cycle = reservation
            await apply_cycle_balance_delta(
                self.db,
                subscription,
                -fee_delta,
                BalanceReasonEnum.PHONE_RENTAL,
                cycle,
                {"phone_id": str(phone_id), "rental_reservation_entry_id": str(debit.id)},
            )

        revived = await self.revive_suspended_phones(workspace_id) if fee_delta < 0 else []
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone_id, finalized_phone.status)
        await publish_phone_statuses(workspace_id, revived)
        logger.info(f"Attached {finalized_phone.source.value} phone {finalized_phone.id} for workspace {workspace_id}")
        return finalized_phone

    async def _claim_pooled_number(
        self,
        workspace_id: UUID,
        country_code: str,
        source: PhoneNumberSourceEnum,
        assistant_id: UUID | None,
        friendly_name: str | None,
        capabilities: dict,
        marketed_number: str | None,
        number_code: str | None,
        cost_source: str,
    ) -> PhoneNumber | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        admitted, reason = rental_admission(subscription, new_rental=False)
        if not admitted:
            raise PermissionError(reason)
        query = self._pooled_eligible_query(country_code).limit(1)
        if number_code is not None:
            query = query.where(PhoneNumber.sip_provider_resource_id == number_code)
        result = await lock_rows_skipping_locked(self.db, query)
        phone = result.scalars().first()
        if phone is None or is_platform_number(phone.phone_number):
            await self.db.commit()
            return None

        fee = phone.monthly_fee_minor
        balance = subscription.credit_balance
        if balance < fee:
            raise InsufficientBalanceError(required_minor=fee, available_minor=balance)

        phone_id = phone.id
        phone_country = phone.country_code
        attached = AttachedRental(
            provider_resource_id=phone.sip_provider_resource_id,
            e164_number=phone.phone_number,
            monthly_fee_minor=fee,
        )
        phone.workspace_id = workspace_id
        phone.rental_reservation_id = None
        phone.assistant_id = assistant_id
        phone.friendly_name = friendly_name
        phone.capabilities = capabilities
        phone.marketed_number = marketed_number
        phone.source = source
        set_phone_status(phone, PhoneNumberStatusEnum.PROVISIONING, "перенос номера")
        phone.pooled_at = None
        await self.db.commit()

        try:
            await self._resolve_rental_manager(phone_country).ensure_forwarding(attached)
        except (NumberManagementError, UnsupportedCountryError) as e:
            logger.warning(f"Pool-claim forwarding failed for phone {phone_id}; falling back to buy: {e}")
            await self._repool_claim(phone_id)
            return None

        return await self._finalize_pool_claim(phone_id, workspace_id, fee, source, cost_source)

    async def _repool_claim(self, phone_id: UUID) -> None:
        workspace_id = (
            await self.db.execute(select(PhoneNumber.workspace_id).where(PhoneNumber.id == phone_id))
        ).scalar_one_or_none()
        if workspace_id is None:
            return
        await lock_workspace_subscription(self.db, workspace_id)
        result = await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        phone = result.scalar_one_or_none()
        if (
            phone is not None
            and phone.workspace_id == workspace_id
            and phone.status == PhoneNumberStatusEnum.PROVISIONING
        ):
            self.pool_rented_phone(phone)
        await self.db.commit()

    async def _finalize_pool_claim(
        self,
        phone_id: UUID,
        workspace_id: UUID,
        fee: int,
        source: PhoneNumberSourceEnum,
        cost_source: str,
    ) -> PhoneNumber | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        result = await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        phone = result.scalar_one_or_none()
        if phone is None or phone.status != PhoneNumberStatusEnum.PROVISIONING or phone.workspace_id != workspace_id:
            await self.db.commit()
            return None

        admitted, reason = rental_admission(subscription, new_rental=False)
        if not admitted or subscription.credit_balance < fee:
            self.pool_rented_phone(phone)
            await self.db.commit()
            if not admitted:
                raise PermissionError(reason)
            raise InsufficientBalanceError(required_minor=fee, available_minor=subscription.credit_balance)

        now = utcnow()
        await apply_balance_delta(
            self.db,
            subscription,
            -fee,
            BalanceReasonEnum.PHONE_RENTAL,
            {"workspace_id": str(workspace_id)},
        )
        record_rental_cost(
            self.db,
            workspace_id,
            phone_id,
            fee,
            "rental_attach_from_pool",
            cost_source,
            {"source": source.value, "monthly_fee_minor": fee, "setup_fee_minor": 0},
        )
        set_phone_status(phone, PhoneNumberStatusEnum.ACTIVE, "номер подключён")
        phone.released_at = None
        start_rental_month(phone, now)
        await self.db.commit()
        await publish_phone_status_changed(workspace_id, phone_id, phone.status)
        logger.info(f"Claimed pooled phone {phone_id} for workspace {workspace_id} (no setup fee)")
        return phone

    async def _release_lost_reservation(
        self,
        attached: AttachedRental,
        phone_id: UUID,
        workspace_id: UUID,
        expected_monthly: int,
        cost_source: str,
    ) -> NoReturn:
        phone = (
            await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        ).scalar_one_or_none()
        if phone is None:
            stale = self.db.identity_map.get(self.db.identity_key(PhoneNumber, (phone_id,)))
            if stale is not None:
                self.db.expunge(stale)
            phone = PhoneNumber(
                id=phone_id,
                phone_number=attached.e164_number,
                country_code=country_for_e164(attached.e164_number),
                source=PhoneNumberSourceEnum.PROVIDER_RENTED,
                status=PhoneNumberStatusEnum.PROVISIONING,
            )
            self.db.add(phone)
        if phone.workspace_id in (None, workspace_id):
            phone.phone_number = attached.e164_number
            phone.sip_provider_resource_id = attached.provider_resource_id
            phone.monthly_fee_minor = attached.monthly_fee_minor or expected_monthly
            self.pool_rented_phone(phone)

        workspace_exists = await self.db.scalar(select(Workspace.id).where(Workspace.id == workspace_id))
        if workspace_exists is not None:
            booked_cost = await self.db.scalar(
                select(func.coalesce(func.sum(CostEvent.amount_minor), 0)).where(
                    CostEvent.workspace_id == workspace_id,
                    CostEvent.category == CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                    CostEvent.source == cost_source,
                    CostEvent.currency == CONFIG.DEFAULT_CURRENCY,
                    CostEvent.detail["phone_id"].astext == str(phone_id),
                )
            )
            actual_cost = (attached.monthly_fee_minor or expected_monthly) + attached.setup_fee_minor
            if actual_cost != booked_cost:
                record_rental_cost(
                    self.db,
                    workspace_id,
                    phone_id,
                    actual_cost - booked_cost,
                    "rental_attach_late_success",
                    cost_source,
                )
        else:
            await refresh_archive_obligations(self.db, workspace_id, utcnow())
        await self.db.commit()
        logger.warning(
            f"Reservation {phone_id} was reconciled away before finalize; acquired vendor resource "
            f"{attached.provider_resource_id} retained, financial reconciliation required for workspace {workspace_id}"
        )
        raise RuntimeError(f"Phone reservation {phone_id} was reconciled away before finalize")

    async def _rental_reservation(self, phone: PhoneNumber) -> tuple[BalanceEntry, SubscriptionUsageCycle] | None:
        if phone.rental_reservation_id is None:
            return None
        debit = (
            await self.db.execute(
                select(BalanceEntry).where(
                    BalanceEntry.workspace_id == phone.workspace_id,
                    BalanceEntry.reason == BalanceReasonEnum.PHONE_RENTAL,
                    BalanceEntry.delta_minor < 0,
                    BalanceEntry.detail["phone_id"].astext == str(phone.id),
                    BalanceEntry.detail["rental_reservation_id"].astext == str(phone.rental_reservation_id),
                )
            )
        ).scalar_one_or_none()
        if debit is None:
            return None
        try:
            starts_at = datetime.fromisoformat((debit.detail or {})["usage_cycle_start"])
        except KeyError, TypeError, ValueError:
            return None
        if starts_at.tzinfo is None:
            return None
        cycle = (
            await lock_and_refresh(
                self.db,
                select(SubscriptionUsageCycle).where(
                    SubscriptionUsageCycle.subscription_id == debit.subscription_id,
                    SubscriptionUsageCycle.starts_at == starts_at,
                ),
            )
        ).scalar_one_or_none()
        return (debit, cycle) if cycle is not None else None

    async def _record_acquired_identity(self, phone_id: UUID, attached: AttachedRental) -> None:
        phone = (
            await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        ).scalar_one_or_none()
        if phone is None or phone.status != PhoneNumberStatusEnum.PROVISIONING:
            return
        phone.phone_number = attached.e164_number
        phone.sip_provider_resource_id = attached.provider_resource_id
        if attached.monthly_fee_minor > 0:
            phone.monthly_fee_minor = attached.monthly_fee_minor
        await self.db.flush()

    async def _compensate_provisional_attach(
        self,
        phone_id: UUID,
        workspace_id: UUID,
        cost_source: str,
    ) -> None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        phone_result = await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == phone_id))
        phone = phone_result.scalar_one_or_none()
        if phone is None or phone.workspace_id != workspace_id or phone.status != PhoneNumberStatusEnum.PROVISIONING:
            return

        reservation = await self._rental_reservation(phone)
        refund_minor = 0
        if reservation is not None and subscription is not None:
            debit, cycle = reservation
            refund_minor = await apply_cycle_balance_delta(
                self.db,
                subscription,
                -debit.delta_minor,
                BalanceReasonEnum.PHONE_RENTAL_REFUND,
                cycle,
                {"phone_id": str(phone_id), "rental_reservation_entry_id": str(debit.id)},
            )
        elif phone.rental_reservation_id is not None or phone.sip_provider_resource_id is None:
            logger.error(
                f"Rental reservation {phone_id} has no complete debit/cycle evidence; compensation held for review"
            )
        else:
            logger.warning(
                f"Phone {phone_id} has no rental reservation; no refund issued, legacy debit requires review"
            )
        acquired = phone.sip_provider_resource_id is not None
        if not acquired and reservation is not None:
            debit, _ = reservation
            record_rental_cost(
                self.db,
                workspace_id,
                phone_id,
                debit.delta_minor,
                "rental_attach_compensation",
                cost_source,
            )

        if acquired:
            self.pool_rented_phone(phone)
        else:
            await self.db.delete(phone)
        revived = (
            await self.revive_suspended_phones(workspace_id)
            if refund_minor > 0 and rental_fulfilment_allowed(subscription)
            else []
        )
        await self.db.commit()
        await publish_phone_statuses(workspace_id, revived)
        logger.info(f"Compensated provisional attach for phone {phone_id}: credit={refund_minor}, acquired={acquired}")

    async def revive_suspended_phones(self, workspace_id: UUID) -> list[PhoneNumber]:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not rental_renewal_allowed(subscription):
            return []

        suspended_result = await lock_and_refresh(
            self.db,
            select(PhoneNumber)
            .where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source.in_([PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING]),
                PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
            )
            .order_by(PhoneNumber.id),
        )
        suspended = list(suspended_result.scalars().all())
        if not suspended:
            return []

        now = utcnow()
        revived: list[PhoneNumber] = []
        for phone in suspended:
            if phone.status != PhoneNumberStatusEnum.SUSPENDED:
                continue
            fee = phone.monthly_fee_minor
            if subscription.credit_balance < fee:
                continue
            await apply_balance_delta(
                self.db, subscription, -fee, BalanceReasonEnum.PHONE_RENTAL, {"phone_id": str(phone.id)}
            )
            record_rental_cost(
                self.db,
                workspace_id,
                phone.id,
                fee,
                "revive_after_credit",
                rental_cost_source_for(phone.country_code),
            )
            set_phone_status(phone, PhoneNumberStatusEnum.ACTIVE, "номер подключён")
            phone.suspended_until = None
            start_rental_month(phone, now)
            revived.append(phone)

        if revived:
            logger.info(f"Revived {len(revived)} suspended phone(s) for workspace {workspace_id}")
        return revived

    async def suspend_workspace_rented_phones(self, workspace_id: UUID, until: datetime) -> list[PhoneNumber]:
        await lock_workspace_subscription(self.db, workspace_id)
        result = await lock_and_refresh(
            self.db,
            select(PhoneNumber)
            .where(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                PhoneNumber.status.in_([PhoneNumberStatusEnum.ACTIVE, PhoneNumberStatusEnum.SUSPENDED]),
            )
            .order_by(PhoneNumber.id),
        )
        suspended: list[PhoneNumber] = []
        for phone in result.scalars().all():
            if is_platform_number(phone.phone_number):
                continue
            if phone.status == PhoneNumberStatusEnum.ACTIVE:
                set_phone_status(phone, PhoneNumberStatusEnum.SUSPENDED, "подписка не действует")
            if phone.suspended_until is None or phone.suspended_until < until:
                phone.suspended_until = until
            suspended.append(phone)
        await self.db.flush()
        return suspended

    async def count_releasable_phones(self, workspace_id: UUID) -> int:
        phones = (await self.db.execute(releasable_phones(workspace_id))).scalars().all()
        return sum(1 for phone in phones if not is_platform_number(phone.phone_number))

    async def release_workspace_rented_phones(self, workspace_id: UUID) -> list[PhoneNumber]:
        await lock_workspace_subscription(self.db, workspace_id)
        result = await lock_and_refresh(self.db, releasable_phones(workspace_id))
        phones = list(result.scalars().all())
        released_phones: list[PhoneNumber] = []
        for phone in phones:
            if is_platform_number(phone.phone_number):
                continue
            if phone.source == PhoneNumberSourceEnum.PROVIDER_RENTED and phone.sip_provider_resource_id:
                self.pool_rented_phone(phone)
            else:
                set_phone_status(phone, PhoneNumberStatusEnum.RELEASED, "номер отключён")
                phone.released_at = utcnow()
            released_phones.append(phone)
        await self.db.flush()
        return released_phones

    async def release_expired_suspended_phones(self) -> list[tuple[UUID, str]]:
        now = utcnow()
        result = await self.db.execute(
            select(PhoneNumber.id).where(
                PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
                PhoneNumber.suspended_until.isnot(None),
                PhoneNumber.suspended_until <= now,
            )
        )
        phone_ids = list(result.scalars().all())
        released: list[tuple[UUID, str]] = []
        for pid in phone_ids:
            workspace_id = (
                await self.db.execute(select(PhoneNumber.workspace_id).where(PhoneNumber.id == pid))
            ).scalar_one_or_none()
            if workspace_id is None:
                continue
            await lock_workspace_subscription(self.db, workspace_id)
            locked = await lock_and_refresh(self.db, select(PhoneNumber).where(PhoneNumber.id == pid))
            phone = locked.scalar_one_or_none()
            if (
                phone is None
                or phone.workspace_id != workspace_id
                or phone.status != PhoneNumberStatusEnum.SUSPENDED
                or phone.suspended_until is None
                or phone.suspended_until > now
                or is_platform_number(phone.phone_number)
            ):
                await self.db.commit()
                continue
            number = phone.phone_number
            if phone.source == PhoneNumberSourceEnum.PROVIDER_RENTED and phone.sip_provider_resource_id:
                workspace_id = phone.workspace_id
                self.pool_rented_phone(phone)
                await self.db.commit()
                await publish_phone_status_changed(workspace_id, pid, PhoneNumberStatusEnum.POOLED)
                released.append((workspace_id, number))
                continue
            set_phone_status(phone, PhoneNumberStatusEnum.RELEASED, "номер отключён")
            phone.released_at = utcnow()
            workspace_id = phone.workspace_id
            await self.db.commit()
            await publish_phone_status_changed(workspace_id, pid, PhoneNumberStatusEnum.RELEASED)
            released.append((workspace_id, number))
        return released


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
    country = country_for_e164(e164_phone_number)
    return country.value if country else None


async def get_phone_number_service(db: AsyncSession = Depends(get_db)) -> PhoneNumberService:
    return PhoneNumberService(db)
