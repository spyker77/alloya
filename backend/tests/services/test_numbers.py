import json

import pytest

from src.enums.telephony import SipTransportEnum
from src.services.numbers import AttachedSipTrunk, SipTestResult, SipTrunkSpec


def test_sip_trunk_spec_defaults_for_ip_acl():
    spec = SipTrunkSpec(
        sip_uri="sip:trunk.example.com",
        transport=SipTransportEnum.UDP,
        e164_number="+14155551234",
    )
    assert spec.auth_username is None
    assert spec.auth_password is None
    assert spec.register_required is True
    assert spec.outbound_proxy is None


def test_sip_trunk_spec_full_authenticated():
    spec = SipTrunkSpec(
        sip_uri="sips:secure.example.com:5061",
        transport=SipTransportEnum.TLS,
        e164_number="+74951234567",
        auth_username="alloya",
        auth_password="hunter2",
        outbound_proxy="proxy.example.com:5060",
    )
    assert spec.auth_username == "alloya"
    assert spec.transport == SipTransportEnum.TLS


def test_sip_trunk_spec_is_frozen():
    spec = SipTrunkSpec(
        sip_uri="sip:trunk.example.com",
        transport=SipTransportEnum.UDP,
        e164_number="+14155551234",
    )
    with pytest.raises(AttributeError):
        spec.auth_password = "leaked"  # type: ignore[misc]


def test_sip_trunk_spec_equality_by_value():
    base = {
        "sip_uri": "sip:trunk.example.com",
        "transport": SipTransportEnum.UDP,
        "e164_number": "+14155551234",
        "auth_username": "u",
        "auth_password": "p",
    }
    assert SipTrunkSpec(**base) == SipTrunkSpec(**base)
    assert SipTrunkSpec(**base) != SipTrunkSpec(**{**base, "auth_username": "x"})


def test_attached_sip_trunk_minimal():
    attached = AttachedSipTrunk(provider_resource_id="vox-trunk-42")
    assert attached.provider_resource_id == "vox-trunk-42"
    assert attached.extra == {}


def test_attached_sip_trunk_extra_is_per_instance():
    a = AttachedSipTrunk(provider_resource_id="x")
    b = AttachedSipTrunk(provider_resource_id="y")
    a.extra["k"] = "v"
    assert "k" not in b.extra


@pytest.mark.parametrize(
    "succeeded,reason,latency_ms",
    [
        (True, None, 42),
        (False, "SIP 401: Unauthorized", None),
        (False, "stale", 1234),
    ],
)
def test_sip_test_result_serializable_to_jsonb(succeeded, reason, latency_ms):
    result = SipTestResult(succeeded=succeeded, reason=reason, latency_ms=latency_ms)
    json.dumps({"succeeded": result.succeeded, "reason": result.reason, "latency_ms": result.latency_ms})
