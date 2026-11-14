import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from uuid import UUID

from livekit import api
from livekit.api.twirp_client import TwirpError

from src.enums.telephony import SipTransportEnum
from src.infrastructure.livekit import livekit_api
from src.services.numbers import SipRouteChangedError

logger = logging.getLogger(__name__)

SIP_ROOM_PREFIX = "alloya-call"
PLATFORM_INBOUND_TRUNK_NAME = "exolve-inbound"
PLATFORM_TRUNK_ATTRIBUTE = "alloya.platformTrunk"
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
    address = sip_uri.strip()
    scheme, sep, remainder = address.partition(":")
    if sep and scheme.lower() in ("sip", "sips"):
        return remainder.strip()
    return address


def unique_named[T](items: Iterable[T], name: str) -> T | None:
    matches = [item for item in items if item.name == name]
    if len(matches) > 1:
        raise SipRouteChangedError(f"Ambiguous SIP resource name: {name!r}")
    return next(iter(matches), None)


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

    async def find_outbound_trunk(self, phone_id: UUID, number: str) -> api.SIPOutboundTrunkInfo | None:
        async with self._client() as lk:
            response = await lk.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest(numbers=[number]))
        trunk = unique_named(response.items, f"byoc-out-{phone_id}")
        if trunk and list(trunk.numbers) != [number]:
            raise SipRouteChangedError()
        return trunk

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
        allowed_addresses: list[str],
    ) -> str:
        trunk = api.SIPInboundTrunkInfo(name=name, numbers=numbers, allowed_addresses=allowed_addresses)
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
        except Exception as exc:
            if isinstance(exc, TwirpError) and exc.code == "not_found":
                return True
            logger.exception(f"Error deleting LiveKit SIP trunk {trunk_id}")
            return False

    async def get_inbound_trunk(self, trunk_id: str) -> api.SIPInboundTrunkInfo | None:
        async with self._client() as lk:
            resp = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest(trunk_ids=[trunk_id]))
        return next((t for t in resp.items if t.sip_trunk_id == trunk_id), None)

    async def get_outbound_trunk(self, trunk_id: str) -> api.SIPOutboundTrunkInfo | None:
        async with self._client() as lk:
            resp = await lk.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest(trunk_ids=[trunk_id]))
        return next((t for t in resp.items if t.sip_trunk_id == trunk_id), None)

    async def update_inbound_credentials(self, expected: api.SIPInboundTrunkInfo, password: str) -> None:
        live = await self.get_inbound_trunk(expected.sip_trunk_id)
        if (
            live is None
            or live.name != expected.name
            or list(live.numbers) != list(expected.numbers)
            or expected.allowed_addresses
            or live.allowed_addresses
            or live.auth_username != expected.auth_username
            or live.auth_password != expected.auth_password
        ):
            raise SipRouteChangedError()
        async with self._client() as lk:
            await lk.sip.update_inbound_trunk_fields(expected.sip_trunk_id, auth_password=password)

    async def update_outbound_credentials(self, expected: api.SIPOutboundTrunkInfo, password: str) -> None:
        live = await self.get_outbound_trunk(expected.sip_trunk_id)
        if (
            live is None
            or live.name != expected.name
            or list(live.numbers) != list(expected.numbers)
            or live.transport != expected.transport
            or live.address != expected.address
            or live.auth_username != expected.auth_username
            or live.auth_password != expected.auth_password
        ):
            raise SipRouteChangedError()
        async with self._client() as lk:
            await lk.sip.update_outbound_trunk_fields(expected.sip_trunk_id, auth_password=password)

    async def get_individual_dispatch_rule(self, rule_id: str) -> api.SIPDispatchRuleInfo | None:
        async with self._client() as lk:
            response = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest(dispatch_rule_ids=[rule_id]))
        rule = next((item for item in response.items if item.sip_dispatch_rule_id == rule_id), None)
        if rule is not None and (len(rule.trunk_ids) != 1 or not rule.rule.HasField("dispatch_rule_individual")):
            raise SipRouteChangedError()
        return rule

    async def find_dispatch_rule(self, name: str, inbound_trunk_id: str) -> api.SIPDispatchRuleInfo | None:
        async with self._client() as lk:
            response = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest(trunk_ids=[inbound_trunk_id]))
        rule = unique_named(response.items, name)
        if rule is not None and (
            list(rule.trunk_ids) != [inbound_trunk_id] or not rule.rule.HasField("dispatch_rule_individual")
        ):
            raise SipRouteChangedError()
        return rule

    async def dispatch_rule_matches(self, rule_id: str, inbound_trunk_id: str) -> bool:
        rule = await self.get_individual_dispatch_rule(rule_id)
        return bool(
            rule
            and list(rule.trunk_ids) == [inbound_trunk_id]
            and rule.rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX
        )

    async def create_dispatch_rule(self, name: str, inbound_trunk_id: str) -> str:
        rule = api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=SIP_ROOM_PREFIX))
        req = api.CreateSIPDispatchRuleRequest(
            rule=rule,
            trunk_ids=[inbound_trunk_id],
            name=name,
            attributes={PLATFORM_TRUNK_ATTRIBUTE: inbound_trunk_id} if name == PLATFORM_DISPATCH_RULE_NAME else {},
        )
        async with self._client() as lk:
            info = await lk.sip.create_dispatch_rule(req)
        logger.info(f"Created LiveKit SIP dispatch rule {info.sip_dispatch_rule_id} ({name})")
        return info.sip_dispatch_rule_id

    async def update_dispatch_rule(self, rule_id: str, name: str, inbound_trunk_id: str) -> bool:
        existing = await self.get_individual_dispatch_rule(rule_id)
        if existing is None:
            return False
        if existing.name != name or (
            name != PLATFORM_DISPATCH_RULE_NAME and list(existing.trunk_ids) != [inbound_trunk_id]
        ):
            raise SipRouteChangedError()
        existing.trunk_ids[:] = [inbound_trunk_id]
        existing.rule.dispatch_rule_individual.room_prefix = SIP_ROOM_PREFIX
        if name == PLATFORM_DISPATCH_RULE_NAME:
            existing.attributes[PLATFORM_TRUNK_ATTRIBUTE] = inbound_trunk_id
        async with self._client() as lk:
            await lk.sip.update_dispatch_rule(rule_id, existing)
        logger.info(f"Updated LiveKit SIP dispatch rule {rule_id} ({name})")
        return True

    async def reconcile_platform_dispatch_rule(self) -> str | None:
        async with self._client() as lk:
            trunks = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())
            trunk = unique_named(trunks.items, PLATFORM_INBOUND_TRUNK_NAME)
            if trunk is None:
                logger.info(
                    f"no inbound trunk named {PLATFORM_INBOUND_TRUNK_NAME!r}; platform dispatch rule left alone"
                )
                return None
            rules = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())
            rule = unique_named(rules.items, PLATFORM_DISPATCH_RULE_NAME)
            if (
                rule is not None
                and list(rule.trunk_ids) == [trunk.sip_trunk_id]
                and rule.attributes.get(PLATFORM_TRUNK_ATTRIBUTE) == trunk.sip_trunk_id
                and rule.rule.dispatch_rule_individual.room_prefix == SIP_ROOM_PREFIX
            ):
                return rule.sip_dispatch_rule_id
        if rule is None:
            return await self.create_dispatch_rule(PLATFORM_DISPATCH_RULE_NAME, trunk.sip_trunk_id)
        if not await self.update_dispatch_rule(
            rule.sip_dispatch_rule_id,
            PLATFORM_DISPATCH_RULE_NAME,
            trunk.sip_trunk_id,
        ):
            raise SipRouteChangedError("Platform dispatch rule disappeared during reconciliation")
        return rule.sip_dispatch_rule_id

    async def delete_dispatch_rule(self, rule_id: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.sip.delete_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule_id))
            return True
        except Exception as exc:
            if isinstance(exc, TwirpError) and exc.code == "not_found":
                return True
            logger.exception(f"Error deleting LiveKit SIP dispatch rule {rule_id}")
            return False
