import logging
import time
from typing import Any

import httpx

from src.config import CONFIG
from src.enums.telephony import SipTransportEnum
from src.infrastructure.numbers.voximplant_api import VoximplantApi
from src.services.numbers import (
    AttachedSipTrunk,
    NumberManagementError,
    SipTestResult,
    SipTrunkInvalidError,
    SipTrunkSpec,
)

logger = logging.getLogger(__name__)

_TRANSPORT_TO_VOXIMPLANT: dict[SipTransportEnum, str] = {
    SipTransportEnum.UDP: "udp",
    SipTransportEnum.TCP: "tcp",
    SipTransportEnum.TLS: "tls",
}


class VoximplantNumberManager:
    def __init__(self, *, http_client: httpx.AsyncClient) -> None:
        self._api = VoximplantApi(http_client)

    async def attach_byoc_sip(self, spec: SipTrunkSpec) -> AttachedSipTrunk:
        if spec.transport not in _TRANSPORT_TO_VOXIMPLANT:
            raise SipTrunkInvalidError(f"Unsupported SIP transport for Voximplant: {spec.transport}")

        sip_payload: dict[str, Any] = {
            "sip_username": spec.auth_username or "",
            "proxy": spec.sip_uri,
            "is_persistent": "true" if spec.register_required else "false",
            "transport": _TRANSPORT_TO_VOXIMPLANT[spec.transport],
        }
        if spec.auth_password:
            sip_payload["sip_password"] = spec.auth_password
        if spec.outbound_proxy:
            sip_payload["outbound_proxy"] = spec.outbound_proxy

        # AddSipRegistration creates a new resource; no idempotency key.
        registration = await self._api.post_non_idempotent("AddSipRegistration", sip_payload)
        sip_registration_id = _require_str(registration, "sip_registration_id")

        # BindSipRegistration creates a new binding; non-idempotent.
        await self._api.post_non_idempotent(
            "BindSipRegistration",
            {
                "sip_registration_id": sip_registration_id,
                "rule_id": CONFIG.VOXIMPLANT_RULE_ID,
                "bind": "true",
            },
        )

        return AttachedSipTrunk(
            provider_resource_id=sip_registration_id,
            extra={"rule_id": CONFIG.VOXIMPLANT_RULE_ID},
        )

    async def detach_byoc_sip(self, attached: AttachedSipTrunk) -> None:
        # Idempotent: Voximplant returns code 102 ("not found") for an
        # already-released registration; swallow so retries of a stuck
        # RELEASING transition don't fail.
        try:
            await self._api.post_idempotent(
                "DelSipRegistration",
                {"sip_registration_id": attached.provider_resource_id},
            )
        except NumberManagementError as e:
            if "not found" in str(e).lower() or "code 102" in str(e).lower():
                logger.info(
                    "Voximplant SIP registration %s already detached; treating as success",
                    attached.provider_resource_id,
                )
                return
            raise

    async def test_byoc_sip(self, attached: AttachedSipTrunk) -> SipTestResult:
        # Reads Voximplant's cached registration status; idempotent. A
        # real synthetic call would burn minutes — cache query is good
        # enough for the daily healthcheck signal.
        started_at = time.monotonic()
        try:
            response = await self._api.post_idempotent(
                "GetSipRegistrations",
                {"sip_registration_id": attached.provider_resource_id},
            )
        except NumberManagementError as e:
            return SipTestResult(succeeded=False, reason=f"Voximplant rejected status query: {e}")

        registrations = response.get("result") or []
        if not registrations:
            return SipTestResult(succeeded=False, reason="Voximplant has no record of this SIP registration")

        record = registrations[0]
        latency_ms = int((time.monotonic() - started_at) * 1000)

        if record.get("successful"):
            return SipTestResult(succeeded=True, latency_ms=latency_ms)

        status_code = record.get("status_code")
        message = record.get("error_message") or "registration failed"
        reason = f"SIP {status_code}: {message}" if status_code else message
        return SipTestResult(succeeded=False, reason=reason, latency_ms=latency_ms)


def _require_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise NumberManagementError(f"Voximplant response missing required field {key!r}: {payload}")
    return value
