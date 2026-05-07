from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from src.enums.telephony import SipTransportEnum
from src.infrastructure.numbers.voximplant_number_manager import VoximplantNumberManager
from src.services.numbers import (
    AttachedSipTrunk,
    NumberManagementError,
    SipAuthenticationError,
    SipReachabilityError,
    SipTrunkInvalidError,
    SipTrunkSpec,
)


def _stub_voximplant_credentials(monkeypatch) -> None:
    monkeypatch.setattr("src.config.CONFIG.VOXIMPLANT_ACCOUNT_ID", "acc-test")
    monkeypatch.setattr("src.config.CONFIG.VOXIMPLANT_API_KEY_ID", "key-test")
    monkeypatch.setattr("src.config.CONFIG.VOXIMPLANT_RULE_ID", "rule-test")


def _spec(**overrides) -> SipTrunkSpec:
    base = {
        "sip_uri": "sip:trunk.example.com",
        "transport": SipTransportEnum.UDP,
        "e164_number": "+74951234567",
    }
    base.update(overrides)
    return SipTrunkSpec(**base)


async def test_attach_registers_and_binds(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/AddSipRegistration"):
            return httpx.Response(200, json={"sip_registration_id": "vox-trunk-99"})
        if request.url.path.endswith("/BindSipRegistration"):
            return httpx.Response(200, json={"result": True})
        return httpx.Response(404)

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    attached = await manager.attach_byoc_sip(
        _spec(auth_username="alloya", auth_password="hunter2", sip_uri="sip:trunk.mts.ru:5060")
    )

    assert attached.provider_resource_id == "vox-trunk-99"
    assert attached.extra["rule_id"] == "rule-test"
    assert len(seen) == 2

    add_form = dict(parse_qsl(seen[0].read().decode()))
    assert add_form["account_id"] == "acc-test"
    assert add_form["api_key"] == "key-test"
    assert add_form["sip_username"] == "alloya"
    assert add_form["sip_password"] == "hunter2"
    assert add_form["proxy"] == "sip:trunk.mts.ru:5060"
    assert add_form["transport"] == "udp"

    bind_form = dict(parse_qsl(seen[1].read().decode()))
    assert bind_form["sip_registration_id"] == "vox-trunk-99"
    assert bind_form["bind"] == "true"


async def test_attach_ip_acl_omits_password(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)
    captured: dict[str, Any] = {}

    def handler(request):
        captured["body"] = dict(parse_qsl(request.read().decode()))
        if request.url.path.endswith("/AddSipRegistration"):
            return httpx.Response(200, json={"sip_registration_id": "vox-99"})
        return httpx.Response(200, json={"result": True})

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    await manager.attach_byoc_sip(_spec(auth_username=None, auth_password=None))
    assert "sip_password" not in captured["body"]


async def test_attach_outbound_proxy_forwarded(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)
    captured: dict[str, str] = {}

    def handler(request):
        if request.url.path.endswith("/AddSipRegistration"):
            captured.update(dict(parse_qsl(request.read().decode())))
            return httpx.Response(200, json={"sip_registration_id": "vox-99"})
        return httpx.Response(200, json={"result": True})

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    await manager.attach_byoc_sip(_spec(outbound_proxy="proxy.example.com:5060"))
    assert captured["outbound_proxy"] == "proxy.example.com:5060"


@pytest.mark.parametrize(
    "response_factory,expected_exc,reason_substring",
    [
        # Voximplant 200-OK envelopes that carry an error.
        (
            lambda req: httpx.Response(200, json={"error": {"code": 401, "msg": "Invalid SIP creds"}}),
            SipAuthenticationError,
            "Invalid SIP creds",
        ),
        (
            lambda req: httpx.Response(200, json={"error": {"code": 403, "msg": "Forbidden"}}),
            SipAuthenticationError,
            "Forbidden",
        ),
        (
            lambda req: httpx.Response(200, json={"error": {"code": 200, "msg": "Quota exceeded"}}),
            NumberManagementError,
            "Quota exceeded",
        ),
        # Transport-level failures translate to reachability errors.
        (
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timed out", request=req)),
            SipReachabilityError,
            "timed out",
        ),
        (
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("dns failure", request=req)),
            SipReachabilityError,
            "dns failure",
        ),
        # HTTP-status failures.
        (lambda req: httpx.Response(503, text="upstream down"), NumberManagementError, "503"),
        (lambda req: httpx.Response(404, text="route not found"), NumberManagementError, "404"),
        # 200 OK with malformed body — required field missing.
        (
            lambda req: httpx.Response(200, json={"unrelated": "shape"}),
            NumberManagementError,
            "sip_registration_id",
        ),
    ],
    ids=[
        "auth-401",
        "auth-403",
        "generic-error-envelope",
        "read-timeout",
        "connect-error",
        "http-503",
        "http-404",
        "missing-required-field",
    ],
)
async def test_attach_error_mapping(mock_httpx_client, response_factory, expected_exc, reason_substring, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)

    def handler(request):
        result = response_factory(request)
        if isinstance(result, httpx.Response):
            return result
        next(result)  # pragma: no cover

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    with pytest.raises(expected_exc) as exc_info:
        await manager.attach_byoc_sip(_spec())
    assert reason_substring in str(exc_info.value)
    assert not isinstance(exc_info.value, SipAuthenticationError) or expected_exc is SipAuthenticationError


async def test_attach_unsupported_transport_rejected_locally(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)
    from src.infrastructure.numbers import voximplant_number_manager as vnm

    original = vnm._TRANSPORT_TO_VOXIMPLANT.copy()
    try:
        vnm._TRANSPORT_TO_VOXIMPLANT.pop(SipTransportEnum.TLS, None)
        manager = VoximplantNumberManager(http_client=mock_httpx_client(lambda r: httpx.Response(200)))
        with pytest.raises(SipTrunkInvalidError):
            await manager.attach_byoc_sip(_spec(transport=SipTransportEnum.TLS))
    finally:
        vnm._TRANSPORT_TO_VOXIMPLANT.clear()
        vnm._TRANSPORT_TO_VOXIMPLANT.update(original)


async def test_detach_happy_path(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"result": True})

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    await manager.detach_byoc_sip(AttachedSipTrunk(provider_resource_id="vox-99"))
    assert dict(parse_qsl(seen[0].read().decode()))["sip_registration_id"] == "vox-99"


@pytest.mark.parametrize(
    "error_payload",
    [
        {"error": {"code": 102, "msg": "Sip registration not found"}},
        {"error": {"code": 999, "msg": "registration not found anywhere"}},
    ],
    ids=["code-102", "message-not-found"],
)
async def test_detach_swallows_already_gone(mock_httpx_client, error_payload, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)

    def handler(request):
        return httpx.Response(200, json=error_payload)

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    await manager.detach_byoc_sip(AttachedSipTrunk(provider_resource_id="vox-gone"))


async def test_detach_propagates_real_failures(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)

    def handler(request):
        return httpx.Response(200, json={"error": {"code": 500, "msg": "Internal error"}})

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError):
        await manager.detach_byoc_sip(AttachedSipTrunk(provider_resource_id="vox-99"))


async def test_test_byoc_sip_registered(mock_httpx_client, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)

    def handler(request):
        return httpx.Response(
            200,
            json={"result": [{"sip_registration_id": "vox-99", "successful": True, "status_code": 200}]},
        )

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    result = await manager.test_byoc_sip(AttachedSipTrunk(provider_resource_id="vox-99"))
    assert result.succeeded is True
    assert result.latency_ms is not None and result.latency_ms >= 0


@pytest.mark.parametrize(
    "result_payload,reason_substring",
    [
        (
            {"result": [{"successful": False, "status_code": 401, "error_message": "Unauthorized"}]},
            "401",
        ),
        ({"result": []}, "no record"),
        ({"error": {"code": 200, "msg": "rate limited"}}, "rate limited"),
    ],
    ids=["unregistered-401", "no-record", "provider-error"],
)
async def test_test_byoc_sip_failure_modes(mock_httpx_client, result_payload, reason_substring, monkeypatch):
    _stub_voximplant_credentials(monkeypatch)

    def handler(request):
        return httpx.Response(200, json=result_payload)

    manager = VoximplantNumberManager(http_client=mock_httpx_client(handler))
    result = await manager.test_byoc_sip(AttachedSipTrunk(provider_resource_id="vox-99"))
    assert result.succeeded is False
    assert reason_substring.lower() in (result.reason or "").lower()
