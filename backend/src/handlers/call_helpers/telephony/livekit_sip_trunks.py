import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from livekit import api

from src.enums.telephony import SipTransportEnum
from src.infrastructure.livekit import livekit_api

logger = logging.getLogger(__name__)

SIP_ROOM_PREFIX = "call"


def outbound_room_name(job_id: UUID) -> str:
    return str(job_id)


def is_call_room(room_name: str) -> bool:
    if room_name.startswith(f"{SIP_ROOM_PREFIX}_"):
        return True
    try:
        UUID(room_name)
    except ValueError:
        return False
    return True


TRANSPORT_MAP: dict[SipTransportEnum, int] = {
    SipTransportEnum.UDP: api.SIPTransport.SIP_TRANSPORT_UDP,
    SipTransportEnum.TCP: api.SIPTransport.SIP_TRANSPORT_TCP,
    SipTransportEnum.TLS: api.SIPTransport.SIP_TRANSPORT_TLS,
}


def parse_sip_address(sip_uri: str) -> str:
    scheme, sep, remainder = sip_uri.partition(":")
    if sep and scheme.lower() in ("sip", "sips"):
        return remainder.strip() or sip_uri
    return sip_uri.strip()


class LiveKitSipTrunkManager:
    def _api(self) -> api.LiveKitAPI:
        return livekit_api()  # a method (not inlined) so tests can monkeypatch the client's LiveKit API

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[api.LiveKitAPI]:
        lk = self._api()
        try:
            yield lk
        finally:
            await lk.aclose()

    async def create_outbound_trunk(
        self,
        name: str,
        address: str,
        transport: SipTransportEnum,
        numbers: list[str],
        username: str | None,
        password: str | None,
    ) -> str:
        trunk = api.SIPOutboundTrunkInfo(
            name=name,
            address=address,
            transport=TRANSPORT_MAP[transport],
            numbers=numbers,
        )
        if username is not None:
            trunk.auth_username = username
        if password is not None:
            trunk.auth_password = password
        async with self._client() as lk:
            info = await lk.sip.create_sip_outbound_trunk(api.CreateSIPOutboundTrunkRequest(trunk=trunk))
        logger.info(f"Created LiveKit outbound SIP trunk {info.sip_trunk_id} ({name})")
        return info.sip_trunk_id

    async def create_inbound_trunk(
        self,
        name: str,
        numbers: list[str],
        auth_username: str | None,
        auth_password: str | None,
    ) -> str:
        trunk = api.SIPInboundTrunkInfo(name=name, numbers=numbers)
        if auth_username is not None:
            trunk.auth_username = auth_username
        if auth_password is not None:
            trunk.auth_password = auth_password
        async with self._client() as lk:
            info = await lk.sip.create_sip_inbound_trunk(api.CreateSIPInboundTrunkRequest(trunk=trunk))
        logger.info(f"Created LiveKit inbound SIP trunk {info.sip_trunk_id} ({name})")
        return info.sip_trunk_id

    async def delete_trunk(self, trunk_id: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.sip.delete_sip_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=trunk_id))
            return True
        except Exception:
            logger.exception(f"Error deleting LiveKit SIP trunk {trunk_id}")
            return False

    async def inbound_trunk_exists(self, trunk_id: str) -> bool:
        try:
            async with self._client() as lk:
                resp = await lk.sip.list_sip_inbound_trunk(api.ListSIPInboundTrunkRequest(trunk_ids=[trunk_id]))
        except Exception:
            logger.exception(f"Error listing LiveKit inbound SIP trunk {trunk_id}")
            return False
        return any(t.sip_trunk_id == trunk_id for t in resp.items)

    async def dispatch_rule_exists(self, rule_id: str) -> bool:
        try:
            async with self._client() as lk:
                resp = await lk.sip.list_sip_dispatch_rule(api.ListSIPDispatchRuleRequest(dispatch_rule_ids=[rule_id]))
        except Exception:
            logger.exception(f"Error listing LiveKit SIP dispatch rule {rule_id}")
            return False
        return any(r.sip_dispatch_rule_id == rule_id for r in resp.items)

    async def create_dispatch_rule(self, name: str, inbound_trunk_id: str) -> str:
        rule = api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=SIP_ROOM_PREFIX))
        req = api.CreateSIPDispatchRuleRequest(rule=rule, trunk_ids=[inbound_trunk_id], name=name)
        async with self._client() as lk:
            info = await lk.sip.create_sip_dispatch_rule(req)
        logger.info(f"Created LiveKit SIP dispatch rule {info.sip_dispatch_rule_id} ({name})")
        return info.sip_dispatch_rule_id

    async def delete_dispatch_rule(self, rule_id: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.sip.delete_sip_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule_id))
            return True
        except Exception:
            logger.exception(f"Error deleting LiveKit SIP dispatch rule {rule_id}")
            return False
