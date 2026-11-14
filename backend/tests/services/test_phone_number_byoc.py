import asyncio
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from livekit import api
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    InboundCallErrorEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SipTransportEnum,
)
from src.infrastructure.db import async_session_maker
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import ByocSipCreate, PhoneNumberResponse
from src.services.call import CallService
from src.services.call_session import CallSessionService
from src.services.compliance import ActiveCallsPreventDeletion, retry_pending_external_deletions, stage_sip_revocations
from src.services.numbers import PhoneNumberAlreadyRegistered, PhoneNumberProvisioningError, SipRouteChangedError
from src.services.phone_number import PhoneNumberService, _country_code_for, outbound_phones
from src.utils.time_utils import utcnow
from tests.conftest import FakeCrypto, FakeSipTrunkManager
from tests.handlers._factories import make_call_row


def _make_service(db_session, sip_trunk_manager: FakeSipTrunkManager | None = None) -> PhoneNumberService:
    return PhoneNumberService(
        db_session,
        crypto=FakeCrypto(),
        sip_trunk_manager=sip_trunk_manager or FakeSipTrunkManager(),
    )


def _make_byoc_request(phone_number: str = "+74951234567", **overrides) -> ByocSipCreate:
    payload: dict[str, Any] = {
        "phone_number": phone_number,
        "sip_uri": "sip:80.75.130.99:5060",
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

    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.source == PhoneNumberSourceEnum.BYOC_SIP
    assert phone.sip_uri == "sip:80.75.130.99:5060"
    assert phone.sip_username == "alloya-tenant"
    assert phone.sip_password_ciphertext == b"hunter2"
    assert phone.sip_password_version == 1
    assert phone.country_code == "RU"

    assert len(trunks.outbound_calls) == 1
    out = trunks.outbound_calls[0]
    assert out["address"] == "80.75.130.99:5060"
    assert out["transport"] == SipTransportEnum.UDP
    assert out["numbers"] == [phone.phone_number]
    assert out["username"] == "alloya-tenant"
    assert out["password"] == "hunter2"

    assert phone.sip_provider_resource_id == "OT_1"
    assert phone.sip_inbound_trunk_id is None and phone.sip_dispatch_rule_id is None
    assert not trunks.inbound_calls and not trunks.dispatch_calls
    check = await service.test_byoc_sip(phone.id, test_user.workspace_id)
    assert check and check.succeeded


@pytest.mark.parametrize(
    ("proxy", "address"),
    [
        ("proxy.mts.ru:5061", "proxy.mts.ru:5061"),
        ("sip:proxy.mts.ru:5061", "proxy.mts.ru:5061"),
        ("шsips:5060", "шsips:5060"),
    ],
)
async def test_attach_outbound_proxy_overrides_invite_address(db_session, test_user, proxy, address):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    number = await service.attach_byoc_sip(_make_byoc_request(sip_outbound_proxy=proxy), test_user.workspace_id)

    assert trunks.outbound_calls[0]["address"] == address
    assert (await db_session.scalars(outbound_phones(test_user.workspace_id))).one() == number


@pytest.mark.parametrize("secure_field", ["sip_uri", "sip_outbound_proxy"])
async def test_secure_address_with_plaintext_transport_keeps_only_inbound(db_session, test_user, secure_field):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    workspace_id = test_user.workspace_id
    number = await service.attach_byoc_sip(_make_byoc_request(), workspace_id)
    other = await service.attach_byoc_sip(_make_byoc_request("+74951234568"), workspace_id)
    outbound = number.sip_provider_resource_id
    inbound = await trunks.create_inbound_trunk(
        f"byoc-in-{number.id}",
        [number.phone_number],
        number.sip_username,
        "hunter2",
        [],
    )
    rule = await trunks.create_dispatch_rule(f"byoc-dispatch-{number.id}", inbound)
    number.sip_inbound_trunk_id, number.sip_dispatch_rule_id = inbound, rule
    queued = make_call_row(
        workspace_id=workspace_id,
        assistant_id=None,
        direction=CallDirectionEnum.OUTGOING,
        status=CallStatusEnum.PROCESSING,
        phone_number_id=number.id,
        outgoing_number=number.phone_number,
    )
    db_session.add(queued)
    setattr(number, secure_field, "\t\u00a0SIPS:80.75.130.99:5060")
    await db_session.commit()

    assert (await db_session.scalars(outbound_phones(workspace_id))).all() == [other]
    view = PhoneNumberResponse.model_validate(number)
    assert view.supports_inbound and not view.supports_outbound
    assert (
        await CallSessionService(db_session).claim_outbound_dial(queued.id, workspace_id, None, number.phone_number)
        is None
    )
    await db_session.refresh(queued)
    assert queued.status == CallStatusEnum.ERROR and queued.dial_claimed_at is None
    diagnostic = await service.test_byoc_sip(number.id, workspace_id)
    assert diagnostic and not diagnostic.succeeded
    with pytest.raises(SipRouteChangedError):
        await service.rotate_sip_password(number.id, workspace_id, "replacement")
    await trunks.delete_trunk(outbound)
    with pytest.raises(SipRouteChangedError):
        await service.retry_attach_byoc_sip(number.id, workspace_id)
    assert await trunks.find_outbound_trunk(number.id, number.phone_number) is None
    await db_session.refresh(number)
    assert (
        number.status,
        number.sip_provider_resource_id,
        number.sip_inbound_trunk_id,
        number.sip_dispatch_rule_id,
    ) == (PhoneNumberStatusEnum.ACTIVE, outbound, inbound, rule)
    assert (await trunks.get_inbound_trunk(inbound)).auth_password == "hunter2"
    assert await trunks.dispatch_rule_matches(rule, inbound)


async def test_attach_provisioning_failure_marks_failed(db_session, test_user):
    trunks = FakeSipTrunkManager(create_error=RuntimeError("livekit down"))
    service = _make_service(db_session, trunks)

    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert phone.last_test_result["succeeded"] is False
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
    assert trunks.outbound_calls[0]["username"] is None
    assert trunks.outbound_calls[0]["password"] is None


@pytest.mark.parametrize(
    "phone_number,expected_country",
    [
        ("+74951234567", "RU"),
        ("+77012345678", "KZ"),
        ("+12025551234", None),
        ("+375291234567", "BY"),
        ("+442071234567", None),
    ],
    ids=["ru", "kz", "us", "by", "uk"],
)
def test_country_code_for(phone_number, expected_country):
    assert _country_code_for(phone_number) == expected_country


async def test_outbound_probe_detects_changed_or_unavailable_route(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    outbound = trunks.outbound_trunks[phone.sip_provider_resource_id]
    outbound.numbers[:] = ["+74950000001"]
    assert not (await service.test_byoc_sip(phone.id, test_user.workspace_id)).succeeded
    trunks.existing_ids.clear()
    assert not (await service.test_byoc_sip(phone.id, test_user.workspace_id)).succeeded
    trunks.get_outbound_trunk = AsyncMock(side_effect=RuntimeError("livekit unavailable"))
    assert not (await service.test_byoc_sip(phone.id, test_user.workspace_id)).succeeded


async def test_reconcile_dispatch_rule_replaces_a_stale_room_namespace(db_session, create_phone_number):
    phone = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_legacy",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.update({"IT_live", "DR_legacy"})
    trunks.mismatched_dispatch_ids.add("DR_legacy")
    assert await _make_service(db_session, trunks).reconcile_byoc_dispatch_rule(phone.id)
    await db_session.refresh(phone)
    assert phone.sip_dispatch_rule_id == "DR_legacy"
    assert trunks.deleted_ids == [] and trunks.dispatch_calls == []
    assert trunks.dispatch_update_calls == [
        {"rule_id": "DR_legacy", "name": f"byoc-dispatch-{phone.id}", "inbound_trunk_id": "IT_live"}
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
    trunks.inbound_trunks["IT_live"] = api.SIPInboundTrunkInfo(
        numbers=[phone.phone_number],
        allowed_addresses=["80.75.130.99", "80.75.130.101"],
    )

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
    service = PhoneNumberService(db_session, crypto=FakeCrypto())

    deleted = await service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.RELEASED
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


async def test_delete_byoc_sip_blocked_during_provisioning(db_session, create_phone_number, test_user):
    phone = await create_phone_number(
        phone_number="+74951230008",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    service = _make_service(db_session)

    with pytest.raises(PhoneNumberProvisioningError):
        await service.delete_phone_number(phone.id, test_user.workspace_id)


async def test_delete_byoc_removes_row_and_retries_unconfirmed_trunk(
    db_session,
    create_phone_number,
    test_user,
    monkeypatch,
):
    phone = await create_phone_number(
        phone_number="+74951230005",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="OT_del",
        sip_inbound_trunk_id="IT_del",
        sip_dispatch_rule_id="DR_del",
    )
    trunks = FakeSipTrunkManager()
    trunks.existing_ids.update({"IT_del", "OT_del", "DR_del"})
    trunks.inbound_trunks["IT_del"] = api.SIPInboundTrunkInfo(name=f"byoc-in-{phone.id}", numbers=[phone.phone_number])
    trunks.outbound_trunks["OT_del"] = api.SIPOutboundTrunkInfo(
        name=f"byoc-out-{phone.id}",
        numbers=[phone.phone_number],
    )
    trunks.dispatch_rules["DR_del"] = api.SIPDispatchRuleInfo(
        sip_dispatch_rule_id="DR_del",
        name=f"byoc-dispatch-{phone.id}",
        trunk_ids=["IT_del"],
        rule=api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="alloya-call")),
    )
    remove_trunk = trunks.delete_trunk

    async def defer_inbound(trunk_id):
        return False if trunk_id == "IT_del" else await remove_trunk(trunk_id)

    monkeypatch.setattr(trunks, "delete_trunk", defer_inbound)
    service = _make_service(db_session, trunks)
    assert await service.delete_phone_number(phone.id, test_user.workspace_id)
    assert await service.get_phone_number_by_id(phone.id, test_user.workspace_id) is None
    assert set(trunks.deleted_ids) == {"OT_del", "DR_del"}
    pending = (await db_session.scalars(select(PendingExternalDeletion))).one()
    assert (pending.kind, pending.reference) == (
        ExternalObjectKindEnum.SIP_TRUNK,
        f"{phone.id}/{phone.phone_number}/in/IT_del",
    )
    pending.next_attempt_at = utcnow()
    await db_session.commit()
    monkeypatch.setattr(trunks, "delete_trunk", remove_trunk)
    monkeypatch.setattr("src.services.compliance.LiveKitSipTrunkManager", lambda: trunks)
    assert (await retry_pending_external_deletions(db_session))["finished"] == 1
    assert set(trunks.deleted_ids) == {"OT_del", "IT_del", "DR_del"}
    assert not (await db_session.scalars(select(PendingExternalDeletion))).all()


async def test_retry_failed_row_recreates_missing_objects(db_session, create_phone_number, test_user):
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
        last_test_result={"succeeded": False, "reason": "stale"},
    )
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)

    result = await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.status == PhoneNumberStatusEnum.ACTIVE
    await db_session.refresh(result)
    assert result.last_test_result is None
    assert trunks.deleted_ids == []
    assert len(trunks.outbound_calls) == 1
    assert not trunks.inbound_calls and not trunks.dispatch_calls
    assert result.sip_provider_resource_id == "OT_1"
    assert result.sip_inbound_trunk_id is None and result.sip_dispatch_rule_id is None


@pytest.mark.parametrize(
    "fixture_setup",
    [
        {"source": PhoneNumberSourceEnum.PROVIDER_RENTED, "status": PhoneNumberStatusEnum.FAILED},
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

    phone.sip_provider_resource_id = None
    phone.sip_inbound_trunk_id = None
    phone.sip_dispatch_rule_id = None
    await service._provision_byoc_trunks(phone, test_user.workspace_id, "hunter2", None, None)

    assert trunks.deleted_ids == ["OT_2"]
    await db_session.refresh(phone)
    assert phone.sip_provider_resource_id is not None


async def test_outbound_password_rotation_preserves_passwordless_inbound(db_session, test_user):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(
        _make_byoc_request(sip_username=None, sip_password=None),
        test_user.workspace_id,
    )
    phone.sip_inbound_trunk_id = await trunks.create_inbound_trunk(
        f"byoc-in-{phone.id}",
        [phone.phone_number],
        None,
        None,
        [],
    )
    await db_session.commit()
    for password in ("first", "second"):
        await service.rotate_sip_password(phone.id, test_user.workspace_id, password)
        assert trunks.inbound_trunks[phone.sip_inbound_trunk_id].auth_password == ""
        assert trunks.outbound_trunks[phone.sip_provider_resource_id].auth_password == password


@pytest.mark.parametrize("shared", ["rule", "trunk"])
async def test_deferred_cleanup_keeps_a_repurposed_dispatch_rule(db_session, test_user, monkeypatch, shared):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    inbound_id = await trunks.create_inbound_trunk(f"byoc-in-{phone.id}", [phone.phone_number], "owner", "secret", [])
    rule_id = await trunks.create_dispatch_rule(f"byoc-dispatch-{phone.id}", inbound_id)
    phone.sip_inbound_trunk_id, phone.sip_dispatch_rule_id = inbound_id, rule_id
    await db_session.commit()
    if shared == "trunk":
        trunks.inbound_trunks[inbound_id].numbers.append("+74951239999")
    with monkeypatch.context() as blocked:
        if shared == "rule":
            blocked.setattr(trunks, "delete_dispatch_rule", AsyncMock(return_value=False))
        assert await service.delete_phone_number(phone.id, test_user.workspace_id)
    if shared == "rule":
        trunks.dispatch_rules[rule_id].trunk_ids.append("IT_other")
    pending = list(await db_session.scalars(select(PendingExternalDeletion)))
    for row in pending:
        row.next_attempt_at = utcnow()
    await db_session.commit()
    monkeypatch.setattr("src.services.compliance.LiveKitSipTrunkManager", lambda: trunks)
    assert (await retry_pending_external_deletions(db_session))["failed"] == (2 if shared == "trunk" else 1)
    assert rule_id in trunks.existing_ids and rule_id not in trunks.deleted_ids


async def test_reconnect_cannot_adopt_outbound_trunk_pending_deletion(db_session, test_user, monkeypatch):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    await stage_sip_revocations(
        db_session,
        test_user.workspace_id,
        phone.id,
        phone.phone_number,
        phone.sip_provider_resource_id,
        None,
        None,
        None,
    )
    phone.sip_provider_resource_id = None
    phone.status = PhoneNumberStatusEnum.FAILED
    await db_session.commit()

    find_trunk = AsyncMock(wraps=trunks.find_outbound_trunk)
    monkeypatch.setattr(trunks, "find_outbound_trunk", find_trunk)
    with pytest.raises(PhoneNumberProvisioningError):
        await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)
    find_trunk.assert_not_awaited()
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.FAILED
    assert phone.sip_provider_resource_id is None

    pending = (await db_session.scalars(select(PendingExternalDeletion))).one()
    pending.next_attempt_at = utcnow()
    await db_session.commit()
    monkeypatch.setattr("src.services.compliance.LiveKitSipTrunkManager", lambda: trunks)
    assert (await retry_pending_external_deletions(db_session))["finished"] == 1
    await service.retry_attach_byoc_sip(phone.id, test_user.workspace_id)
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.sip_provider_resource_id == "OT_2" and "OT_2" in trunks.existing_ids
    assert "OT_1" not in trunks.existing_ids


async def test_compensation_for_missing_rule_preserves_its_replacement(db_session, test_user, monkeypatch):
    trunks = FakeSipTrunkManager()
    service = _make_service(db_session, trunks)
    phone = await service.attach_byoc_sip(_make_byoc_request(), test_user.workspace_id)
    inbound = await trunks.create_inbound_trunk(f"byoc-in-{phone.id}", [phone.phone_number], "owner", "secret", [])
    name = f"byoc-dispatch-{phone.id}"
    old = await trunks.create_dispatch_rule(name, inbound)
    await stage_sip_revocations(
        db_session,
        test_user.workspace_id,
        phone.id,
        phone.phone_number,
        None,
        None,
        old,
        inbound,
    )
    await trunks.delete_dispatch_rule(old)
    replacement = await trunks.create_dispatch_rule(name, inbound)
    phone.sip_inbound_trunk_id, phone.sip_dispatch_rule_id = inbound, replacement
    pending = (await db_session.scalars(select(PendingExternalDeletion))).one()
    pending.next_attempt_at = utcnow()
    await db_session.commit()
    monkeypatch.setattr("src.services.compliance.LiveKitSipTrunkManager", lambda: trunks)
    assert (await retry_pending_external_deletions(db_session))["finished"] == 1
    assert await trunks.get_individual_dispatch_rule(replacement)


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
        with pytest.raises(PhoneNumberAlreadyRegistered):
            await _make_service(db_session).attach_byoc_sip(
                _make_byoc_request(phone.phone_number),
                test_user.workspace_id,
            )
    finally:
        release_workspace(token)


async def test_duplicate_sip_registration_keeps_first_settings_and_one_trunk(committed_billing_world):
    workspace_id = committed_billing_world.workspace_id
    number = "+74951230099"
    trunks = FakeSipTrunkManager()

    async with async_session_maker() as holder, async_session_maker() as other, async_session_maker() as observer:
        holder_pid = await holder.scalar(select(func.pg_backend_pid()))
        other_pid = await other.scalar(select(func.pg_backend_pid()))
        async with AsyncSession(
            bind=await holder.connection(),
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        ) as first:
            winner = await _make_service(first, trunks).attach_byoc_sip(_make_byoc_request(number), workspace_id)
        pending = asyncio.create_task(
            _make_service(other, trunks).attach_byoc_sip(
                _make_byoc_request(number, sip_uri="sip:second.example.com"), workspace_id
            )
        )
        try:
            async with asyncio.timeout(5):
                while holder_pid not in await observer.scalar(select(func.pg_blocking_pids(other_pid))):
                    await asyncio.sleep(0.01)
        finally:
            await holder.commit()
        with pytest.raises(PhoneNumberAlreadyRegistered):
            await pending
        assert await other.scalar(select(PhoneNumber.id).where(PhoneNumber.phone_number == number)) == winner.id
        assert winner.sip_uri == _make_byoc_request(number).sip_uri
        assert len(trunks.outbound_calls) == 1


@pytest.mark.parametrize("delete_first", [True, False])
async def test_number_deletion_orders_against_first_dial_slot(committed_billing_world, delete_first):
    workspace_id = committed_billing_world.workspace_id
    async with async_session_maker() as db:
        phone = PhoneNumber(
            workspace_id=workspace_id,
            phone_number="+74951230011",
            status=PhoneNumberStatusEnum.ACTIVE,
            source=PhoneNumberSourceEnum.BYOC_SIP,
            sip_provider_resource_id="ST_business",
        )
        db.add(phone)
        await db.flush()
        call = make_call_row(
            workspace_id=workspace_id,
            assistant_id=None,
            direction=CallDirectionEnum.OUTGOING,
            status=CallStatusEnum.PROCESSING,
            phone_number_id=phone.id,
            outgoing_number=phone.phone_number,
        )
        db.add(call)
        await db.commit()

    async with async_session_maker() as eraser, async_session_maker() as dialer, async_session_maker() as observer:
        sessions = CallSessionService(dialer)
        numbers = _make_service(eraser)
        first, second = (eraser, dialer) if delete_first else (dialer, eraser)
        await first.execute(select(PhoneNumber.id).where(PhoneNumber.id == phone.id).with_for_update())
        first_pid = await first.scalar(select(func.pg_backend_pid()))
        second_pid = await second.scalar(select(func.pg_backend_pid()))

        async def delete_claimed():
            with pytest.raises(ActiveCallsPreventDeletion):
                await numbers.delete_phone_number(phone.id, workspace_id)
            await eraser.rollback()

        async with asyncio.TaskGroup() as tasks:
            if delete_first:
                waiting = tasks.create_task(
                    sessions.claim_outbound_dial(call.id, workspace_id, None, phone.phone_number)
                )
            else:
                waiting = tasks.create_task(delete_claimed())
            async with asyncio.timeout(5):
                while first_pid not in await observer.scalar(select(func.pg_blocking_pids(second_pid))):
                    await asyncio.sleep(0.01)
            if delete_first:
                assert await numbers.delete_phone_number(phone.id, workspace_id)
            else:
                assert await sessions.claim_outbound_dial(call.id, workspace_id, None, phone.phone_number)

        row = await observer.get_one(Call, call.id)
        if delete_first:
            assert waiting.result() is None and row.status == CallStatusEnum.ERROR
            assert row.phone_number_id is None and row.dial_claimed_at is None
        else:
            assert row.phone_number_id == phone.id and row.dial_claimed_at
            assert await observer.scalar(select(CallSession.id).where(CallSession.call_id == call.id))
            await sessions.activate_session(call.id, {})
            active_call = await dialer.get_one(Call, call.id)
            active_call.status = CallStatusEnum.COMPLETED
            await dialer.commit()
            await delete_claimed()
            assert (
                await observer.scalar(select(CallSession.status).where(CallSession.call_id == call.id))
                == CallSessionStatusEnum.ACTIVE
            )
            await sessions.end_session(call.id)
            assert await numbers.delete_phone_number(phone.id, workspace_id)


@pytest.mark.parametrize("delete_first", [True, False])
async def test_inbound_admission_and_playback_protect_the_assigned_number(committed_billing_assistant, delete_first):
    assistant = committed_billing_assistant
    async with async_session_maker() as seed:
        phone = PhoneNumber(
            workspace_id=assistant.workspace_id,
            assistant_id=assistant.id,
            phone_number="+70001110061",
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.ACTIVE,
        )
        seed.add(phone)
        await seed.commit()
    async with async_session_maker() as ingress, async_session_maker() as eraser, async_session_maker() as observer:
        numbers = _make_service(eraser)
        calls = CallService(ingress)
        sessions = CallSessionService(ingress)
        first, second = (eraser, ingress) if delete_first else (ingress, eraser)
        first_pid = await first.scalar(select(func.pg_backend_pid()))
        second_pid = await second.scalar(select(func.pg_backend_pid()))
        await first.execute(select(PhoneNumber.id).where(PhoneNumber.id == phone.id).with_for_update())

        async def admit():
            return await calls.process_inbound_call(
                phone.phone_number,
                "+70005556677",
                "CA_inbound_delete",
                "ST_platform",
                True,
            )

        async def remove():
            return await numbers.delete_phone_number(phone.id, assistant.workspace_id)

        async with asyncio.timeout(5):
            pending = asyncio.create_task(admit() if delete_first else remove())
            try:
                while first_pid not in await observer.scalar(select(func.pg_blocking_pids(second_pid))):
                    await asyncio.sleep(0.01)
                if delete_first:
                    assert await remove()
                    assert (await pending).error_code == InboundCallErrorEnum.UNKNOWN_NUMBER
                else:
                    admitted = await admit()
                    assert admitted.success
                    with pytest.raises(ActiveCallsPreventDeletion):
                        await pending
                    await eraser.rollback()
                    assert await sessions.activate_session(admitted.call.id, {})
                    with pytest.raises(ActiveCallsPreventDeletion):
                        await remove()
                    await eraser.rollback()
                    admitted.call.status = CallStatusEnum.COMPLETED
                    await sessions.end_session(admitted.call.id)
                    assert await remove()
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
