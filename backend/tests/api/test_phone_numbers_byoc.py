from typing import Any
from uuid import uuid4

import pytest

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum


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


async def test_attach_201_on_success(test_client, auth_headers, fake_crypto, fake_sip_trunks):
    payload = _byoc_payload()
    response = await test_client.post("/phone-numbers/byoc/sip", json=payload, headers=auth_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["phone_number"] == payload["phone_number"]
    assert body["source"] == "byoc_sip"
    assert body["status"] == "active"
    assert body["is_active"] is True
    assert body["sip_uri"] == "sip:trunk.mts.ru:5060"
    assert "sip_password" not in body
    assert "sip_password_ciphertext" not in body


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
        ("phone_number", "74951234567"),  # missing leading +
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
    test_client, auth_headers, create_phone_number, fake_crypto, fake_sip_trunks
):
    phone = await create_phone_number(
        phone_number="+74951230009",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_inbound_trunk_id="IT_live",
        sip_dispatch_rule_id="DR_live",
    )
    fake_sip_trunks.existing_ids.update({"IT_live", "DR_live"})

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

    assert response.status_code == 200, response.text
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

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "active"
    assert "sip_password" not in body


async def test_rotate_password_404_for_non_byoc(test_client, auth_headers, create_phone_number, fake_crypto):
    phone = await create_phone_number(
        phone_number="+74951230061",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    response = await test_client.post(
        f"/phone-numbers/{phone.id}/sip-password", json={"sip_password": "x"}, headers=auth_headers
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

    response = await test_client.delete(f"/phone-numbers/{phone.id}", headers=auth_headers)
    assert response.status_code == 204

    get_response = await test_client.get(f"/phone-numbers/{phone.id}", headers=auth_headers)
    assert get_response.status_code == 404

    # Both LiveKit trunks torn down (outbound + inbound resource ids).
    assert set(fake_sip_trunks.deleted_ids) == {"OT_del", "IT_del"}
