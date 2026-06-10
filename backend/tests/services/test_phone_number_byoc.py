from typing import Any
from uuid import uuid4

import pytest
from tests.conftest import FakeCrypto, FakeNumberManager, FakeRentalManager

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, SipTransportEnum
from src.schemas.phone_number import ByocSipCreate
from src.services.numbers import (
    AttachedSipTrunk,
    NumberManagementError,
    SipAuthenticationError,
    SipReachabilityError,
    SipTestResult,
)
from src.services.phone_number import PhoneNumberService, _country_code_for


def _make_service(db_session, manager: FakeNumberManager) -> PhoneNumberService:
    return PhoneNumberService(
        db_session,
        number_manager_factory=lambda _e164: manager,
        crypto=FakeCrypto(),
    )


def _make_byoc_request(phone_number: str = "+74951234567", **overrides) -> ByocSipCreate:
    payload: dict[str, Any] = {
        "phone_number": phone_number,
        "sip_uri": "sip:trunk.mts.ru:5060",
        "sip_transport": SipTransportEnum.UDP,
        "sip_username": "alloya-tenant",
        "sip_password": "hunter2",
        "sip_register_required": True,
    }
    payload.update(overrides)
    return ByocSipCreate(**payload)


async def test_attach_happy_path_persists_active_with_encrypted_password(db_session, test_user):
    manager = FakeNumberManager(attach=AttachedSipTrunk(provider_resource_id="vox-trunk-77"))
    service = _make_service(db_session, manager)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.source == PhoneNumberSourceEnum.BYOC_SIP
    assert phone.sip_provider_resource_id == "vox-trunk-77"
    assert phone.sip_password_ciphertext == b"hunter2"
    assert phone.sip_password_version == 1
    assert phone.country_code == "RU"

    spec = manager.attach_calls[0]
    assert spec.sip_uri == "sip:trunk.mts.ru:5060"
    assert spec.transport == SipTransportEnum.UDP
    assert spec.auth_username == "alloya-tenant"
    assert spec.auth_password == "hunter2"


async def test_attach_no_password_skips_encryption(db_session, test_user):
    manager = FakeNumberManager()
    service = _make_service(db_session, manager)

    phone = await service.attach_byoc_sip(
        _make_byoc_request(sip_password=None, sip_username=None),
        test_user.workspace_id,
    )

    assert phone.sip_password_ciphertext is None
    assert phone.sip_password_version is None
    assert phone.status == PhoneNumberStatusEnum.ACTIVE


@pytest.mark.parametrize(
    "manager_error,reason_substring",
    [
        (SipAuthenticationError("auth failure (code 401): Unauthorized"), "401"),
        (SipReachabilityError("Cannot reach Voximplant API: timeout"), "timeout"),
        (NumberManagementError("Voximplant rejected: account suspended"), "suspended"),
    ],
    ids=["auth-failure", "reachability-failure", "generic-provider-error"],
)
async def test_attach_provider_failure_lands_in_failed(db_session, test_user, manager_error, reason_substring):
    manager = FakeNumberManager(attach=manager_error)
    service = _make_service(db_session, manager)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert phone.sip_provider_resource_id is None
    assert phone.last_test_result is not None
    assert phone.last_test_result["succeeded"] is False
    assert reason_substring.lower() in phone.last_test_result["reason"].lower()
    assert phone.last_test_at is not None


async def test_attach_unsupported_country_lands_in_failed(db_session, test_user):
    # Use the real factory so the unsupported-country path is exercised.
    service = PhoneNumberService(db_session, crypto=FakeCrypto())

    phone = await service.attach_byoc_sip(
        _make_byoc_request(phone_number="+442071234567"),
        test_user.workspace_id,
    )

    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert "country" in phone.last_test_result["reason"].lower()


@pytest.mark.parametrize(
    "phone_number,expected_country",
    [
        ("+74951234567", "RU"),
        ("+12025551234", None),
        ("+375291234567", None),
        ("+442071234567", None),
    ],
    ids=["ru", "us", "by", "uk"],
)
def test_country_code_for(phone_number, expected_country):
    assert _country_code_for(phone_number) == expected_country


async def test_test_records_success_into_last_test_result(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230001",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-resource-1",
    )
    manager = FakeNumberManager(test_result=SipTestResult(succeeded=True, latency_ms=120))
    service = _make_service(db_session, manager)

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is True
    await db_session.refresh(phone)
    assert phone.last_test_result["succeeded"] is True
    assert phone.last_test_result["latency_ms"] == 120
    assert phone.last_test_at is not None


async def test_test_records_failure_with_reason(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230002",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-resource-2",
    )
    manager = FakeNumberManager(test_result=SipTestResult(succeeded=False, reason="SIP 408: Timeout"))
    service = _make_service(db_session, manager)

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is False
    await db_session.refresh(phone)
    assert phone.last_test_result["reason"] == "SIP 408: Timeout"


@pytest.mark.parametrize(
    "fixture_setup",
    [
        # Non-BYOC source.
        {"source": PhoneNumberSourceEnum.PROVIDER_RENTED, "status": PhoneNumberStatusEnum.ACTIVE},
    ],
    ids=["non-byoc"],
)
async def test_test_returns_none_for_inapplicable_rows(db_session, create_phone_number, test_user, fixture_setup):
    phone = await create_phone_number(phone_number=f"+74951230{uuid4().int % 1000:03d}", **fixture_setup)
    service = _make_service(db_session, FakeNumberManager())

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)
    assert result is None


async def test_test_returns_none_for_missing_phone(db_session, test_user):
    service = _make_service(db_session, FakeNumberManager())
    result = await service.test_byoc_sip(uuid4(), test_user.workspace_id)
    assert result is None


async def test_test_returns_failure_for_unattached_byoc(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230004",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PENDING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session, FakeNumberManager())

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)
    assert result is not None
    assert result.succeeded is False
    assert "not been attached" in (result.reason or "")


async def test_delete_forwarding_releases_rented_receiver(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230006",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-receiver-6",
        country_code="RU",
    )
    rental_manager = FakeRentalManager()
    service = PhoneNumberService(
        db_session,
        number_manager_factory=lambda _e164: FakeNumberManager(),
        rental_manager_factory=lambda _cc: rental_manager,
        crypto=FakeCrypto(),
    )

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    assert len(rental_manager.deactivate_calls) == 1
    assert rental_manager.deactivate_calls[0].provider_resource_id == "vox-receiver-6"


async def test_delete_blocked_while_rented_provisioning(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="P-prov0000000000007",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session, FakeNumberManager())

    with pytest.raises(ValueError):
        await service.delete_phone_number(phone.id, test_user.workspace_id)


async def test_delete_byoc_sip_allowed_during_provisioning(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230008",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session, FakeNumberManager())

    assert await service.delete_phone_number(phone.id, test_user.workspace_id) is True


async def test_delete_byoc_calls_detach(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230005",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-resource-5",
    )
    manager = FakeNumberManager()
    service = _make_service(db_session, manager)

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    assert len(manager.detach_calls) == 1
    assert manager.detach_calls[0].provider_resource_id == "vox-resource-5"


@pytest.mark.parametrize(
    "source,resource_id",
    [
        (PhoneNumberSourceEnum.PROVIDER_RENTED, None),
        (PhoneNumberSourceEnum.BYOC_SIP, None),
    ],
    ids=["provider-rented", "byoc-without-resource-id"],
)
async def test_delete_skips_detach_when_not_applicable(db_session, create_phone_number, test_user, source, resource_id):
    phone = await create_phone_number(
        phone_number=f"+74951230{uuid4().int % 1000:03d}",
        source=source,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id=resource_id,
    )
    manager = FakeNumberManager()
    service = _make_service(db_session, manager)

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    assert manager.detach_calls == []


async def test_delete_succeeds_when_detach_fails(db_session, create_phone_number, test_user, caplog):
    phone = await create_phone_number(
        phone_number="+74951230007",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-stuck",
    )
    manager = FakeNumberManager(detach_error=NumberManagementError("Voximplant 503"))
    service = _make_service(db_session, manager)

    with caplog.at_level("WARNING"):
        deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    assert await service.get_phone_number_by_id(phone.id, test_user.workspace_id) is None
    assert any("detach failed" in r.message.lower() for r in caplog.records)


async def test_retry_failed_row_to_active(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230020",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_username="u",
        sip_password_ciphertext=b"hunter2",
        sip_password_version=1,
        sip_register_required=True,
        last_test_result={"succeeded": False, "reason": "stale"},
    )
    manager = FakeNumberManager(attach=AttachedSipTrunk(provider_resource_id="vox-new-trunk-20"))
    service = _make_service(db_session, manager)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
    assert result.sip_provider_resource_id == "vox-new-trunk-20"
    await db_session.refresh(result)
    assert result.last_test_result is None
    assert manager.attach_calls[0].auth_password == "hunter2"


async def test_retry_active_detaches_old_trunk_first(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230021",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_provider_resource_id="vox-old-trunk-21",
        sip_register_required=True,
    )
    manager = FakeNumberManager(attach=AttachedSipTrunk(provider_resource_id="vox-new-trunk-21"))
    service = _make_service(db_session, manager)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.sip_provider_resource_id == "vox-new-trunk-21"
    assert len(manager.detach_calls) == 1
    assert manager.detach_calls[0].provider_resource_id == "vox-old-trunk-21"


@pytest.mark.parametrize(
    "manager_error,reason_substring",
    [
        (SipAuthenticationError("Voximplant: 401 Unauthorized"), "401"),
        (SipReachabilityError("dns failure"), "dns"),
        (NumberManagementError("rejected"), "rejected"),
    ],
    ids=["auth", "reach", "generic"],
)
async def test_retry_provider_failure_lands_in_failed(
    db_session, create_phone_number, test_user, manager_error, reason_substring
):
    phone = await create_phone_number(
        phone_number=f"+74951230{uuid4().int % 1000:03d}",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_register_required=True,
    )
    manager = FakeNumberManager(attach=manager_error)
    service = _make_service(db_session, manager)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.FAILED
    assert reason_substring.lower() in result.last_test_result["reason"].lower()


@pytest.mark.parametrize(
    "fixture_setup",
    [
        {"source": PhoneNumberSourceEnum.PROVIDER_RENTED, "status": PhoneNumberStatusEnum.FAILED},
        # Incomplete BYOC row (no sip_uri or transport).
        {
            "source": PhoneNumberSourceEnum.BYOC_SIP,
            "status": PhoneNumberStatusEnum.PENDING,
            "sip_uri": None,
            "sip_transport": None,
        },
    ],
    ids=["non-byoc", "incomplete-row"],
)
async def test_retry_returns_none_when_inapplicable(db_session, create_phone_number, test_user, fixture_setup):
    phone = await create_phone_number(phone_number=f"+74951230{uuid4().int % 1000:03d}", **fixture_setup)
    service = _make_service(db_session, FakeNumberManager())

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)
    assert result is None


async def test_retry_unsupported_country_lands_in_failed(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+442071234567",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_register_required=True,
    )
    service = PhoneNumberService(db_session, crypto=FakeCrypto())

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.FAILED
    assert "country" in result.last_test_result["reason"].lower()


async def test_retry_swallows_old_detach_failure(db_session, create_phone_number, test_user, caplog):
    phone = await create_phone_number(
        phone_number="+74951230025",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_provider_resource_id="vox-stuck-old",
        sip_register_required=True,
    )
    manager = FakeNumberManager(
        attach=AttachedSipTrunk(provider_resource_id="vox-new"),
        detach_error=NumberManagementError("Voximplant 503 on detach"),
    )
    service = _make_service(db_session, manager)

    with caplog.at_level("WARNING"):
        result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
    assert result.sip_provider_resource_id == "vox-new"
    assert any("retry" in r.message.lower() and "detach" in r.message.lower() for r in caplog.records)


async def test_rotate_password_persists_new_ciphertext_and_re_attaches(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230030",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_username="u",
        sip_password_ciphertext=b"old-pass",
        sip_password_version=1,
        sip_provider_resource_id="vox-old-30",
        sip_register_required=True,
    )
    manager = FakeNumberManager(attach=AttachedSipTrunk(provider_resource_id="vox-new-30"))
    service = _make_service(db_session, manager)

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "fresh-pass")

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
    assert manager.attach_calls[0].auth_password == "fresh-pass"
    assert phone.sip_password_ciphertext == b"fresh-pass"
    assert phone.sip_password_version == 1


async def test_rotate_password_empty_clears_credentials(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230031",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_password_ciphertext=b"old",
        sip_password_version=1,
        sip_provider_resource_id="vox-old-31",
        sip_register_required=True,
    )
    manager = FakeNumberManager(attach=AttachedSipTrunk(provider_resource_id="vox-new-31"))
    service = _make_service(db_session, manager)

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "")

    assert result is not None
    await db_session.refresh(result)
    assert result.sip_password_ciphertext is None
    assert result.sip_password_version is None
    assert manager.attach_calls[0].auth_password is None


async def test_rotate_password_returns_none_for_non_byoc(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230032",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    service = _make_service(db_session, FakeNumberManager())

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "x")
    assert result is None
