from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import update
from tests.conftest import FakeCrypto, FakeSipTrunkManager

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, SipTransportEnum
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import ByocSipCreate
from src.services.numbers import PhoneNumberProvisioningError
from src.services.phone_number import PhoneNumberService, _country_code_for


def _make_service(db_session, sip_trunk_manager: FakeSipTrunkManager | None = None) -> PhoneNumberService:
    return PhoneNumberService(
        db_session,
        crypto=FakeCrypto(),
        sip_trunk_manager=sip_trunk_manager or FakeSipTrunkManager(),
    )


def _make_byoc_request(phone_number: str = "+74951234567", **overrides) -> ByocSipCreate:
    payload: dict[str, Any] = {
        "phone_number": phone_number,
        "sip_uri": "sip:trunk.mts.ru:5060",
        "sip_transport": SipTransportEnum.UDP,
        "sip_username": "alloya-tenant",
        "sip_password": "hunter2",
    }
    payload.update(overrides)
    return ByocSipCreate(**payload)


async def test_attach_happy_path_provisions_active_with_encrypted_password(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    # Attach provisions outbound + inbound LiveKit trunks, then lands ACTIVE.
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.source == PhoneNumberSourceEnum.BYOC_SIP
    assert phone.sip_uri == "sip:trunk.mts.ru:5060"
    assert phone.sip_username == "alloya-tenant"
    assert phone.sip_password_ciphertext == b"hunter2"
    assert phone.sip_password_version == 1
    assert phone.country_code == "RU"

    # Outbound trunk: digest creds + DID, address parsed from the sip_uri.
    assert len(trunks.outbound_calls) == 1
    out = trunks.outbound_calls[0]
    assert out["address"] == "trunk.mts.ru:5060"
    assert out["transport"] == SipTransportEnum.UDP
    assert out["numbers"] == [phone.phone_number]
    assert out["username"] == "alloya-tenant"
    assert out["password"] == "hunter2"

    # Inbound trunk: DID-scoped, digest auth from the same creds.
    assert len(trunks.inbound_calls) == 1
    inb = trunks.inbound_calls[0]
    assert inb["numbers"] == [phone.phone_number]
    assert inb["auth_username"] == "alloya-tenant"
    assert inb["auth_password"] == "hunter2"

    # Both trunk ids are stored on the row.
    assert phone.sip_provider_resource_id == "OT_1"
    assert phone.sip_inbound_trunk_id == "IT_1"
    assert phone.sip_dispatch_rule_id == "DR_1"

    assert len(trunks.dispatch_calls) == 1  # a dispatch rule routes the inbound trunk to a room, else no agent
    assert trunks.dispatch_calls[0]["inbound_trunk_id"] == "IT_1"


async def test_attach_dispatch_failure_deletes_both_trunks(db_session, test_user):
    trunks = FakeSipTrunkManager(dispatch_error=RuntimeError("livekit dispatch down"))
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert set(trunks.deleted_ids) == {"OT_1", "IT_1"}  # neither trunk leaks when the dispatch rule can't be made
    assert phone.sip_dispatch_rule_id is None


@pytest.mark.parametrize(
    "proxy",
    ["proxy.mts.ru:5061", "sip:proxy.mts.ru:5061"],  # UI collects scheme-less host:port; a scheme is also accepted
    ids=["scheme-less", "scheme-ful"],
)
async def test_attach_outbound_proxy_overrides_invite_address(db_session, test_user, proxy):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    await service.attach_byoc_sip(_make_byoc_request(sip_outbound_proxy=proxy), test_user.workspace_id)

    assert trunks.outbound_calls[0]["address"] == "proxy.mts.ru:5061"


async def test_attach_provisioning_failure_marks_failed(db_session, test_user):
    trunks = FakeSipTrunkManager(create_error=RuntimeError("livekit down"))
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert phone.last_test_result["succeeded"] is False
    assert phone.sip_provider_resource_id is None


async def test_attach_inbound_failure_deletes_orphan_outbound_trunk(db_session, test_user):
    class InboundFailingTrunks(FakeSipTrunkManager):
        async def create_inbound_trunk(self, name, numbers, auth_username, auth_password) -> str:
            raise RuntimeError("livekit inbound down")

    trunks = InboundFailingTrunks()
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.FAILED
    # The already-created outbound trunk is torn down instead of leaking in LiveKit.
    assert trunks.deleted_ids == ["OT_1"]
    assert phone.sip_provider_resource_id is None


async def test_attach_no_password_skips_encryption(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(
        _make_byoc_request(sip_password=None, sip_username=None),
        test_user.workspace_id,
    )

    assert phone.sip_password_ciphertext is None
    assert phone.sip_password_version is None
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    # No creds -> IP-auth trunk: username/password passed through as None.
    assert trunks.outbound_calls[0]["username"] is None
    assert trunks.outbound_calls[0]["password"] is None


@pytest.mark.parametrize(
    "phone_number,expected_country",
    [
        ("+74951234567", "RU"),
        ("+77012345678", "KZ"),  # +7 7xx is Kazakhstan, no longer misfiled as RU
        ("+12025551234", None),
        ("+375291234567", "BY"),
        ("+442071234567", None),
    ],
    ids=["ru", "kz", "us", "by", "uk"],
)
def test_country_code_for(phone_number, expected_country):
    assert _country_code_for(phone_number) == expected_country


async def test_test_reports_success_when_inbound_trunk_exists(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230001",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_seed",
        sip_dispatch_rule_id="DR_seed",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.update({"IT_seed", "DR_seed"})
    service = _make_service(db_session, trunks)

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is True
    await db_session.refresh(phone)
    assert phone.last_test_result["succeeded"] is True
    assert phone.last_test_at is not None


async def test_test_reports_failure_when_inbound_trunk_missing(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230002",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_gone",
    )
    service = _make_service(db_session)  # fake has no seeded ids -> trunk "missing"

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is False


async def test_test_reports_failure_when_dispatch_rule_missing(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230003",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_gone",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.add("IT_live")  # trunk live but dispatch rule gone -> inbound reaches no agent -> red
    service = _make_service(db_session, trunks)

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is False


async def test_test_reports_failure_when_livekit_inspection_fails(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_live",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.add("IT_live")
    trunks.dispatch_rule_matches = AsyncMock(side_effect=RuntimeError("livekit unavailable"))

    result = await _make_service(db_session, trunks).test_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.succeeded is False


async def test_reconcile_dispatch_rule_replaces_a_stale_room_namespace(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_legacy",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.update({"IT_live", "DR_legacy"})
    trunks.mismatched_dispatch_ids.add("DR_legacy")

    changed = await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)

    assert changed is True
    await db_session.refresh(phone)
    assert phone.sip_dispatch_rule_id == "DR_legacy"
    assert trunks.deleted_ids == []
    assert trunks.dispatch_calls == []
    assert trunks.dispatch_update_calls == [
        {
            "rule_id": "DR_legacy",
            "name": f"byoc-dispatch-{phone.id}",
            "inbound_trunk_id": "IT_live",
        }
    ]


async def test_reconcile_dispatch_rule_is_a_noop_when_current(db_session, create_phone_number):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_live",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.update({"IT_live", "DR_live"})

    changed = await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)

    assert changed is False
    assert trunks.dispatch_calls == []
    assert trunks.dispatch_update_calls == []
    assert trunks.deleted_ids == []


async def test_reconcile_dispatch_rule_recreates_a_missing_external_rule(db_session, create_phone_number):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_gone",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.add("IT_live")

    changed = await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)

    assert changed is True
    await db_session.refresh(phone)
    assert phone.sip_dispatch_rule_id == "DR_1"
    assert trunks.dispatch_update_calls[0]["rule_id"] == "DR_gone"
    assert trunks.dispatch_calls == [{"name": f"byoc-dispatch-{phone.id}", "inbound_trunk_id": "IT_live"}]


async def test_reconcile_aborts_when_livekit_state_cannot_be_read(db_session, create_phone_number):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_live",
    )
    trunks = FakeSipTrunkManager()
    trunks.dispatch_rule_matches = AsyncMock(side_effect=RuntimeError("livekit unavailable"))

    with pytest.raises(RuntimeError, match="livekit unavailable"):
        await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)

    assert trunks.dispatch_update_calls == []
    assert trunks.dispatch_calls == []


async def test_reconcile_aborts_when_the_phone_changes_during_the_livekit_probe(db_session, create_phone_number):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_old",
    )
    trunks = FakeSipTrunkManager()

    async def replace_rule(_rule_id, _inbound_trunk_id):
        await db_session.execute(
            update(PhoneNumber).where(PhoneNumber.id == phone.id).values(sip_dispatch_rule_id="DR_replaced")
        )
        await db_session.commit()
        return False

    trunks.dispatch_rule_matches = replace_rule

    changed = await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)

    assert changed is False
    assert trunks.dispatch_update_calls == []
    assert trunks.dispatch_calls == []
    await db_session.refresh(phone)
    assert phone.sip_dispatch_rule_id == "DR_replaced"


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
    service = _make_service(db_session)

    result = await service.test_byoc_sip(phone.id, test_user.workspace_id)
    assert result is None


async def test_test_returns_none_for_missing_phone(db_session, test_user):
    service = _make_service(db_session)
    result = await service.test_byoc_sip(uuid4(), test_user.workspace_id)
    assert result is None


async def test_delete_forwarding_tombstones_rented_receiver(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230006",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="rented-receiver-6",
        country_code="RU",
    )
    service = PhoneNumberService(db_session, crypto=FakeCrypto())  # no rental manager — no provider call may happen

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.RELEASED  # tombstone; the receiver DID stays owned at the provider
    assert phone.released_at is not None


async def test_delete_blocked_while_rented_provisioning(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="P-prov0000000000007",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session)

    with pytest.raises(PhoneNumberProvisioningError):
        await service.delete_phone_number(phone.id, test_user.workspace_id)


async def test_delete_byoc_sip_allowed_during_provisioning(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230008",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session)

    assert await service.delete_phone_number(phone.id, test_user.workspace_id) is True


async def test_delete_byoc_removes_row_and_deletes_trunks(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230005",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="OT_del",
        sip_inbound_trunk_id="IT_del",
        sip_dispatch_rule_id="DR_del",
    )
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    assert await service.get_phone_number_by_id(phone.id, test_user.workspace_id) is None
    # Trunks + dispatch rule all torn down so nothing leaks in LiveKit.
    assert set(trunks.deleted_ids) == {"OT_del", "IT_del", "DR_del"}


async def test_retry_failed_row_deletes_old_and_reprovisions(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230020",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_username="u",
        sip_password_ciphertext=b"hunter2",
        sip_password_version=1,
        sip_provider_resource_id="OT_old",
        sip_inbound_trunk_id="IT_old",
        sip_dispatch_rule_id="DR_old",
        last_test_result={"succeeded": False, "reason": "stale"},
    )
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
    await db_session.refresh(result)
    assert result.last_test_result is None
    # Old trunks + dispatch rule deleted, fresh set created and stored.
    assert set(trunks.deleted_ids) == {"OT_old", "IT_old", "DR_old"}
    assert len(trunks.outbound_calls) == 1
    assert len(trunks.inbound_calls) == 1
    assert result.sip_provider_resource_id == "OT_1"
    assert result.sip_inbound_trunk_id == "IT_1"
    assert result.sip_dispatch_rule_id == "DR_1"


@pytest.mark.parametrize(
    "fixture_setup",
    [
        {"source": PhoneNumberSourceEnum.PROVIDER_RENTED, "status": PhoneNumberStatusEnum.FAILED},
        # Incomplete BYOC row (no sip_uri or transport).
        {
            "source": PhoneNumberSourceEnum.BYOC_SIP,
            "status": PhoneNumberStatusEnum.FAILED,
            "sip_uri": None,
            "sip_transport": None,
        },
    ],
    ids=["non-byoc", "incomplete-row"],
)
async def test_retry_returns_none_when_inapplicable(db_session, create_phone_number, test_user, fixture_setup):
    phone = await create_phone_number(phone_number=f"+74951230{uuid4().int % 1000:03d}", **fixture_setup)
    service = _make_service(db_session)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)
    assert result is None


async def test_rotate_password_persists_new_ciphertext_and_re_registers(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230030",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport=SipTransportEnum.UDP,
        sip_username="u",
        sip_password_ciphertext=b"old-pass",
        sip_password_version=1,
    )
    service = _make_service(db_session)

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "fresh-pass")

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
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
    )
    service = _make_service(db_session)

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "")

    assert result is not None
    await db_session.refresh(result)
    assert result.sip_password_ciphertext is None
    assert result.sip_password_version is None


async def test_rotate_password_returns_none_for_non_byoc(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230032",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    service = _make_service(db_session)

    result = await service.rotate_sip_password(phone.id, test_user.workspace_id, "x")
    assert result is None


async def test_a_lost_reservation_rolls_back_the_trunks_it_just_created(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    phone.status = PhoneNumberStatusEnum.ACTIVE
    await db_session.commit()
    trunks.deleted_ids.clear()

    await service._provision_byoc_trunks(phone, test_user.workspace_id)

    assert len(trunks.deleted_ids) == 3
    await db_session.refresh(phone)
    assert phone.sip_provider_resource_id is not None


async def test_retry_refuses_to_start_a_second_provisioner(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    phone.status = PhoneNumberStatusEnum.PROVISIONING
    await db_session.commit()
    created_before = len(trunks.outbound_calls)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert len(trunks.outbound_calls) == created_before


@pytest.mark.parametrize("held_by", ["another_workspace", "the_pool"])
async def test_a_number_held_anywhere_on_the_platform_is_seen_as_taken(
    db_session,
    test_user,
    create_test_user,
    create_phone_number,
    held_by,
):
    other = await create_test_user()
    overrides = {"workspace_id": None} if held_by == "the_pool" else {}
    phone = await create_phone_number(owner=other, phone_number=f"+7495{uuid4().int % 10_000_000:07d}", **overrides)
    await db_session.flush()

    token = bind_workspace(test_user.workspace_id)
    try:
        exists = await PhoneNumberService(db_session).check_phone_number_exists(phone.phone_number)
    finally:
        release_workspace(token)

    assert exists is True
