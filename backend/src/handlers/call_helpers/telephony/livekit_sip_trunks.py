import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from livekit import api

from src.enums.telephony import SipTransportEnum
from src.infrastructure.livekit import livekit_api

logger = logging.getLogger(__name__)

SIP_ROOM_PREFIX = "alloya-call"
PLATFORM_INBOUND_TRUNK_NAME = "exolve-inbound"
PLATFORM_DISPATCH_RULE_NAME = "exolve-inbound-dispatch"
OUTBOUND_ROOM_PREFIX = "alloya-outbound"


def outbound_room_name(job_id: UUID) -> str:
    return f"{OUTBOUND_ROOM_PREFIX}_{job_id}"


def outbound_call_id(room_name: str) -> UUID | None:
    prefix = f"{OUTBOUND_ROOM_PREFIX}_"
    candidate = room_name.removeprefix(prefix) if room_name.startswith(prefix) else room_name
    try:
        return UUID(candidate)
    except ValueError:
        return None


def is_call_room(room_name: str) -> bool:
    if room_name.startswith(f"{SIP_ROOM_PREFIX}_"):
        return len(room_name) > len(SIP_ROOM_PREFIX) + 1
    return room_name.startswith(f"{OUTBOUND_ROOM_PREFIX}_") and outbound_call_id(room_name) is not None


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
        return livekit_api()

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
            info = await lk.sip.create_outbound_trunk(api.CreateSIPOutboundTrunkRequest(trunk=trunk))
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
            info = await lk.sip.create_inbound_trunk(api.CreateSIPInboundTrunkRequest(trunk=trunk))
        logger.info(f"Created LiveKit inbound SIP trunk {info.sip_trunk_id} ({name})")
        return info.sip_trunk_id

    async def delete_trunk(self, trunk_id: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.sip.delete_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=trunk_id))
            return True
        except Exception:
            logger.exception(f"Error deleting LiveKit SIP trunk {trunk_id}")
            return False

    async def inbound_trunk_exists(self, trunk_id: str) -> bool:
        try:
            async with self._client() as lk:
                resp = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest(trunk_ids=[trunk_id]))
        except Exception:
            logger.exception(f"Error listing LiveKit inbound SIP trunk {trunk_id}")
            return False
        return any(t.sip_trunk_id == trunk_id for t in resp.items)

    async def dispatch_rule_matches(self, rule_id: str, inbound_trunk_id: str) -> bool:
        async with self._client() as lk:
            resp = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest(dispatch_rule_ids=[rule_id]))
        return any(
            item.sip_dispatch_rule_id == rule_id
            and inbound_trunk_id in item.trunk_ids
            and item.rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX
            for item in resp.items
        )

    async def create_dispatch_rule(self, name: str, inbound_trunk_id: str) -> str:
        rule = api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=SIP_ROOM_PREFIX))
        req = api.CreateSIPDispatchRuleRequest(rule=rule, trunk_ids=[inbound_trunk_id], name=name)
        async with self._client() as lk:
            info = await lk.sip.create_dispatch_rule(req)
        logger.info(f"Created LiveKit SIP dispatch rule {info.sip_dispatch_rule_id} ({name})")
        return info.sip_dispatch_rule_id

    async def update_dispatch_rule(self, rule_id: str, name: str, inbound_trunk_id: str) -> bool:
        async with self._client() as lk:
            response = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest(dispatch_rule_ids=[rule_id]))
            if not any(item.sip_dispatch_rule_id == rule_id for item in response.items):
                return False
            replacement = api.SIPDispatchRuleInfo(
                sip_dispatch_rule_id=rule_id,
                name=name,
                trunk_ids=[inbound_trunk_id],
                rule=api.SIPDispatchRule(
                    dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=SIP_ROOM_PREFIX)
                ),
            )
            await lk.sip.update_dispatch_rule(rule_id, replacement)
        logger.info(f"Updated LiveKit SIP dispatch rule {rule_id} ({name})")
        return True

    async def reconcile_platform_dispatch_rule(self) -> str | None:
        async with self._client() as lk:
            trunks = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())
            trunk = next((t for t in trunks.items if t.name == PLATFORM_INBOUND_TRUNK_NAME), None)
            if trunk is None:
                logger.info(
                    f"no inbound trunk named {PLATFORM_INBOUND_TRUNK_NAME!r}; platform dispatch rule left alone"
                )
                return None
            rules = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())
            rule = next((r for r in rules.items if r.name == PLATFORM_DISPATCH_RULE_NAME), None)
            if (
                rule is not None
                and list(rule.trunk_ids) == [trunk.sip_trunk_id]
                and rule.rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX
            ):
                return rule.sip_dispatch_rule_id
        if rule is None:
            return await self.create_dispatch_rule(PLATFORM_DISPATCH_RULE_NAME, trunk.sip_trunk_id)
        await self.update_dispatch_rule(rule.sip_dispatch_rule_id, PLATFORM_DISPATCH_RULE_NAME, trunk.sip_trunk_id)
        return rule.sip_dispatch_rule_id

    async def delete_dispatch_rule(self, rule_id: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.sip.delete_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule_id))
            return True
        except Exception:
            logger.exception(f"Error deleting LiveKit SIP dispatch rule {rule_id}")
            return False
