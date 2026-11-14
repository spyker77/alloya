from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from livekit import api

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, SipTransportEnum
from src.models.phone_number import PhoneNumber
from tests.conftest import rolled_back_session


def _byoc_payload(**overrides) -> dict[str, Any]:
    payload = {
        "phone_number": f"+7495555{str(uuid4().int)[:4]}",
        "sip_uri": "sip:trunk.mts.ru:5060",
        "sip_transport": "udp",
        "sip_username": "alloya-tenant",
        "sip_password": "hunter2",
        "friendly_name": "Test BYOC",
    }
    payload.update(overrides)
    return payload


async def test_attach_201_on_success(
    test_client,
    auth_headers,
    fake_crypto,
    fake_sip_trunks,
    create_test_user,
    auth_headers_for,
    test_assistant,
):
    payload = _byoc_payload(assistant_id=str(test_assistant.id))
    unverified = auth_headers_for(await create_test_user(email_verified=False))
    denied = await test_client.post("/phone-numbers/byoc/sip", json=payload, headers=unverified)
    assert denied.status_code == 403 and not fake_sip_trunks.outbound_calls

    response = await test_client.post("/phone-numbers/byoc/sip", json=payload, headers=auth_headers)
    assert response.status_code == 201
    body = response.json()
    assert (body["phone_number"], body["source"], body["status"]) == (payload["phone_number"], "byoc_sip", "active")
    assert body["supports_outbound"] and not body["supports_inbound"]
    assert payload["sip_password"] not in response.text
    url = f"/phone-numbers/{body['id']}"
    assert (await test_client.get(url, headers=auth_headers)).json()["assistant_id"] is None
    assert (await test_client.post(f"{url}/test", headers=auth_headers)).json()["succeeded"]
    assert (await test_client.post(f"{url}/retry", headers=auth_headers)).json()["status"] == "active"
    rotated = await test_client.post(f"{url}/sip-password", json={"sip_password": "fresh"}, headers=auth_headers)
    assert rotated.json()["status"] == "active"
    assert fake_sip_trunks.outbound_trunks["OT_1"].auth_password == "fresh"
    assert len(fake_sip_trunks.outbound_calls) == 1
    assert not fake_sip_trunks.inbound_calls and not fake_sip_trunks.dispatch_calls


async def test_attach_409_on_duplicate_number(test_client, auth_headers, create_phone_number, fake_crypto):
    await create_phone_number(phone_number="+74955551111")

    response = await test_client.post(
        "/phone-numbers/byoc/sip",
        json=_byoc_payload(phone_number="+74955551111"),
        headers=auth_headers,
    )

    assert response.status_code == 409
    assert "уже зарегистрирован" in response.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "field,value",
    [
        ("sip_uri", "not-a-sip-uri"),
        ("phone_number", "74951234567"),
    ],
    ids=["malformed-sip-uri", "non-e164-phone"],
)
async def test_attach_422_on_validation_failure(test_client, auth_headers, field, value, fake_crypto):
    response = await test_client.post(
        "/phone-numbers/byoc/sip", json=_byoc_payload(**{field: value}), headers=auth_headers
    )
    assert response.status_code == 422


async def test_attach_unauthenticated(test_client, fake_crypto):
    response = await test_client.post("/phone-numbers/byoc/sip", json=_byoc_payload())
    assert response.status_code == 401


async def test_post_test_returns_structured_result(
    test_client,
    auth_headers,
    create_phone_number,
    fake_crypto,
    fake_sip_trunks,
    db_session,
):
    phone = await create_phone_number(
        phone_number="+74951230009",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        sip_uri="sip:80.75.130.99:5060",
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_live",
    )
    phone.sip_provider_resource_id = await fake_sip_trunks.create_outbound_trunk(
        f"byoc-out-{phone.id}",
        "80.75.130.99:5060",
        SipTransportEnum.UDP,
        [phone.phone_number],
        None,
        None,
    )
    phone.sip_transport = SipTransportEnum.UDP
    await db_session.commit()

    response = await test_client.post(f"/phone-numbers/{phone.id}/test", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["succeeded"] is True


@pytest.mark.parametrize(
    "endpoint",
    ["/phone-numbers/{id}/test", "/phone-numbers/{id}/retry"],
    ids=["test", "retry"],
)
async def test_endpoints_404_for_non_byoc(test_client, auth_headers, create_phone_number, endpoint, fake_crypto):
    phone = await create_phone_number(
        phone_number=f"+74951230{uuid4().int % 1000:03d}",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    response = await test_client.post(endpoint.format(id=phone.id), headers=auth_headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    "endpoint",
    ["/phone-numbers/{id}/test", "/phone-numbers/{id}/retry"],
    ids=["test", "retry"],
)
async def test_endpoints_404_for_missing(test_client, auth_headers, endpoint, fake_crypto):
    response = await test_client.post(endpoint.format(id=uuid4()), headers=auth_headers)
    assert response.status_code == 404


async def test_retry_returns_active_after_recovery(
    test_client,
    auth_headers,
    create_phone_number,
    fake_crypto,
    fake_sip_trunks,
):
    phone = await create_phone_number(
        phone_number="+74951230050",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_uri="sip:trunk.example.com",
        sip_transport="udp",
    )

    response = await test_client.post(f"/phone-numbers/{phone.id}/retry", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["status"] == "active"


async def test_rotate_password_returns_active(
    test_client,
    auth_headers,
    create_phone_number,
    fake_crypto,
    fake_sip_trunks,
):
    phone = await create_phone_number(
        phone_number="+74951230060",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_uri="sip:trunk.example.com",
        sip_transport="udp",
        sip_username="u",
        sip_password_ciphertext=b"old",
        sip_password_version=1,
    )

    response = await test_client.post(
        f"/phone-numbers/{phone.id}/sip-password",
        json={"sip_password": "fresh"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "active"
    assert "sip_password" not in body


async def test_reconnect_and_rotation_preserve_manually_restricted_trunk(
    test_client,
    auth_headers,
    create_phone_number,
    fake_crypto,
    fake_sip_trunks,
    db_connection,
):
    response = await test_client.post("/phone-numbers/byoc/sip", json=_byoc_payload(), headers=auth_headers)
    assert response.status_code == 201
    phone_id = UUID(response.json()["id"])
    await _bind_existing_inbound(db_connection, fake_sip_trunks, phone_id)
    inbound = fake_sip_trunks.inbound_trunks["IT_1"]
    outbound = fake_sip_trunks.outbound_trunks["OT_1"]
    for sources in (["80.75.130.99", "80.75.130.101/32"], ["192.0.2.0/24"]):
        inbound.allowed_addresses[:] = sources
        for path, body in [("retry", {}), ("sip-password", {"sip_password": "fresh"})]:
            response = await test_client.post(f"/phone-numbers/{phone_id}/{path}", json=body, headers=auth_headers)
            assert response.status_code == 409, response.text
            assert list(inbound.allowed_addresses) == sources
            assert inbound.auth_password == outbound.auth_password == "hunter2"
    async with rolled_back_session(db_connection) as reader:
        saved = await reader.get(PhoneNumber, phone_id)
        assert (saved.sip_inbound_trunk_id, saved.sip_provider_resource_id, saved.sip_dispatch_rule_id) == (
            "IT_1",
            "OT_1",
            "DR_1",
        )
        assert saved.status == PhoneNumberStatusEnum.ACTIVE and saved.sip_password_ciphertext == b"hunter2"
    assert not fake_sip_trunks.deleted_ids

    pending = await create_phone_number(
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_uri="sip:trunk.example.com",
        sip_transport="udp",
        sip_password_ciphertext=b"old",
        sip_password_version=1,
    )
    response = await test_client.post(
        f"/phone-numbers/{pending.id}/sip-password",
        json={"sip_password": "fresh"},
        headers=auth_headers,
    )
    assert response.status_code == 409
    async with rolled_back_session(db_connection) as reader:
        assert (await reader.get(PhoneNumber, pending.id)).sip_password_ciphertext == b"old"


async def _bind_existing_inbound(db_connection, trunks, phone_id):
    async with rolled_back_session(db_connection) as db:
        phone = await db.get(PhoneNumber, phone_id)
        phone.sip_inbound_trunk_id = await trunks.create_inbound_trunk(
            f"byoc-in-{phone.id}",
            [phone.phone_number],
            phone.sip_username,
            "hunter2",
            [],
        )
        phone.sip_dispatch_rule_id = await trunks.create_dispatch_rule(
            f"byoc-dispatch-{phone.id}",
            phone.sip_inbound_trunk_id,
        )
        await db.commit()


async def test_reconnect_and_rotation_keep_live_trunks_and_carrier_controls(
    test_client,
    auth_headers,
    fake_crypto,
    fake_sip_trunks,
    db_connection,
    test_assistant,
):
    response = await test_client.post(
        "/phone-numbers/byoc/sip",
        json=_byoc_payload(sip_uri="sip:80.75.130.99:5060"),
        headers=auth_headers,
    )
    assert response.status_code == 201
    url = f"/phone-numbers/{response.json()['id']}"
    assignment = {"assistant_id": str(test_assistant.id), "friendly_name": "Входящие"}
    denied = await test_client.patch(url, json=assignment, headers=auth_headers)
    assert denied.status_code == 409, denied.text
    saved = (await test_client.get(url, headers=auth_headers)).json()
    assert saved["assistant_id"] is None and saved["friendly_name"] == "Test BYOC"
    await _bind_existing_inbound(db_connection, fake_sip_trunks, UUID(response.json()["id"]))
    assigned = await test_client.patch(url, json=assignment, headers=auth_headers)
    assert assigned.status_code == 200 and assigned.json()["assistant_id"] == str(test_assistant.id)
    trunk = fake_sip_trunks.inbound_trunks["IT_1"]
    trunk.allowed_numbers.append("+74951230010")
    trunk.media_encryption = api.SIP_MEDIA_ENCRYPT_REQUIRE
    for path, body in [("retry", {}), ("sip-password", {"sip_password": "fresh"})]:
        result = await test_client.post(f"{url}/{path}", json=body, headers=auth_headers)
        assert result.status_code == 200, result.text
        async with rolled_back_session(db_connection) as reader:
            saved = await reader.get(PhoneNumber, UUID(response.json()["id"]))
            assert (saved.sip_inbound_trunk_id, saved.sip_provider_resource_id, saved.sip_dispatch_rule_id) == (
                "IT_1",
                "OT_1",
                "DR_1",
            )
            assert saved.status == PhoneNumberStatusEnum.ACTIVE
            if path == "sip-password":
                assert saved.sip_password_ciphertext == b"fresh"
                assert trunk.auth_password == "fresh"
                assert fake_sip_trunks.outbound_trunks["OT_1"].auth_password == "fresh"
        assert fake_sip_trunks.deleted_ids == []
        assert list(trunk.allowed_numbers) == ["+74951230010"]
        assert trunk.media_encryption == api.SIP_MEDIA_ENCRYPT_REQUIRE


async def test_rotation_reconciles_a_partial_write_without_resetting_a_separate_credential(
    test_client,
    auth_headers,
    fake_crypto,
    fake_sip_trunks,
    db_connection,
    monkeypatch,
):
    response = await test_client.post(
        "/phone-numbers/byoc/sip",
        json=_byoc_payload(sip_uri="sip:80.75.130.99:5060"),
        headers=auth_headers,
    )
    assert response.status_code == 201
    phone_id = UUID(response.json()["id"])
    url = f"/phone-numbers/{phone_id}"
    await _bind_existing_inbound(db_connection, fake_sip_trunks, phone_id)
    inbound = fake_sip_trunks.inbound_trunks["IT_1"]
    outbound = fake_sip_trunks.outbound_trunks["OT_1"]
    rotate = {"sip_password": "fresh"}
    outbound.name = "separate"
    assert (await test_client.post(f"{url}/sip-password", json=rotate, headers=auth_headers)).status_code == 409
    assert inbound.auth_password == outbound.auth_password == "hunter2"
    outbound.name = f"byoc-out-{phone_id}"
    fake_sip_trunks.existing_ids.remove("IT_1")
    assert (await test_client.post(f"{url}/retry", headers=auth_headers)).status_code == 409
    assert len(fake_sip_trunks.inbound_calls) == 1 and not fake_sip_trunks.deleted_ids
    fake_sip_trunks.existing_ids.add("IT_1")
    outbound.auth_username = "separate"
    assert (await test_client.post(f"{url}/sip-password", json=rotate, headers=auth_headers)).status_code == 409
    assert inbound.auth_password == outbound.auth_password == "hunter2"
    outbound.auth_username = inbound.auth_username
    outbound.auth_password = "separate"
    for path, body in [("retry", {}), ("sip-password", rotate)]:
        assert (await test_client.post(f"{url}/{path}", json=body, headers=auth_headers)).status_code == 409
    assert inbound.auth_password == "hunter2" and outbound.auth_password == "separate"
    outbound.auth_password = "hunter2"
    with monkeypatch.context() as scoped:
        scoped.setattr(fake_sip_trunks, "update_inbound_credentials", AsyncMock(side_effect=RuntimeError("busy")))
        failed = await test_client.post(f"{url}/sip-password", json=rotate, headers=auth_headers)
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    assert inbound.auth_password == "hunter2" and outbound.auth_password == "fresh"
    probe = await test_client.post(f"{url}/test", headers=auth_headers)
    assert not probe.json()["succeeded"]
    async with rolled_back_session(db_connection) as reader:
        saved = await reader.get(PhoneNumber, phone_id)
        assert saved.last_test_result == failed.json()["last_test_result"] == probe.json()
        assert saved.sip_password_ciphertext == b"hunter2"
    assert (await test_client.post(f"{url}/retry", headers=auth_headers)).status_code == 409
    recovered = await test_client.post(f"{url}/sip-password", json=rotate, headers=auth_headers)
    assert recovered.status_code == 200 and recovered.json()["status"] == "active"
    assert inbound.auth_password == outbound.auth_password == "fresh"
    assert not fake_sip_trunks.deleted_ids


async def test_rotate_password_404_for_non_byoc(test_client, auth_headers, create_phone_number, fake_crypto):
    phone = await create_phone_number(
        phone_number="+74951230061",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    response = await test_client.post(
        f"/phone-numbers/{phone.id}/sip-password",
        json={"sip_password": "x"},
        headers=auth_headers,
    )
    assert response.status_code == 404


async def test_delete_byoc_removes_row(test_client, auth_headers, create_phone_number, fake_crypto, fake_sip_trunks):
    phone = await create_phone_number(
        phone_number="+74951230011",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="OT_del",
        sip_inbound_trunk_id="IT_del",
    )

    fake_sip_trunks.existing_ids.update({"IT_del", "OT_del"})
    fake_sip_trunks.inbound_trunks["IT_del"] = api.SIPInboundTrunkInfo(
        name=f"byoc-in-{phone.id}",
        numbers=[phone.phone_number, "+74951239999"],
    )
    fake_sip_trunks.outbound_trunks["OT_del"] = api.SIPOutboundTrunkInfo(
        name=f"byoc-out-{phone.id}",
        numbers=[phone.phone_number],
    )
    response = await test_client.delete(f"/phone-numbers/{phone.id}", headers=auth_headers)
    assert response.status_code == 204

    get_response = await test_client.get(f"/phone-numbers/{phone.id}", headers=auth_headers)
    assert get_response.status_code == 404

    assert fake_sip_trunks.deleted_ids == ["OT_del"]
    assert "IT_del" in fake_sip_trunks.existing_ids


async def test_inventory_outage_preserves_credentials_and_allows_retry(
    test_client,
    auth_headers,
    fake_crypto,
    fake_sip_trunks,
    monkeypatch,
    db_connection,
):
    response = await test_client.post("/phone-numbers/byoc/sip", json=_byoc_payload(), headers=auth_headers)
    assert response.status_code == 201
    phone_id = UUID(response.json()["id"])
    url = f"/phone-numbers/{phone_id}"
    with monkeypatch.context() as patch:
        patch.setattr(fake_sip_trunks, "get_outbound_trunk", AsyncMock(side_effect=TimeoutError()))
        for path, body in [("retry", {}), ("sip-password", {"sip_password": "replacement"})]:
            response = await test_client.post(f"{url}/{path}", json=body, headers=auth_headers)
            assert response.status_code == 503 and response.json()["error"]["code"] == "service_unavailable"
    async with rolled_back_session(db_connection) as reader:
        phone = await reader.get_one(PhoneNumber, phone_id)
        assert phone.status == PhoneNumberStatusEnum.ACTIVE and phone.sip_password_ciphertext == b"hunter2"
    assert fake_sip_trunks.outbound_trunks["OT_1"].auth_password == "hunter2"
    assert (await test_client.post(f"{url}/retry", headers=auth_headers)).json()["status"] == "active"
