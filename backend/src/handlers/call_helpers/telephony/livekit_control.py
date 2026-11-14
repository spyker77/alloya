import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from aiohttp import ClientConnectionError, ClientPayloadError
from google.protobuf.message import DecodeError
from livekit import api
from livekit.api.twirp_client import TwirpError

from src.config import CONFIG
from src.handlers.call_helpers.telephony.livekit_sip_trunks import unique_named
from src.infrastructure.livekit import livekit_api
from src.security.destination_filter import looks_like_bad_destination
from src.services.numbers import SipRouteChangedError

logger = logging.getLogger(__name__)

MAX_OUTBOUND_CALL = timedelta(hours=1)
TRANSFER_RING_TIMEOUT = timedelta(seconds=18)
ROOM_ALREADY_GONE = "not_found"


class OutboundTrunkError(RuntimeError):
    pass


class DialAcknowledgementLost(Exception):
    pass


class LiveKitControlClient:
    def _api(self) -> api.LiveKitAPI:
        return livekit_api()

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[api.LiveKitAPI]:
        lk = self._api()
        try:
            yield lk
        finally:
            await lk.aclose()

    async def terminate_call(self, call_sid: str) -> bool:
        try:
            async with self._client() as lk:
                await lk.room.delete_room(api.DeleteRoomRequest(room=call_sid))
        except TwirpError as e:
            if e.code != ROOM_ALREADY_GONE:
                logger.exception(f"Error terminating LiveKit call {call_sid}")
                return False
            logger.info(f"LiveKit call {call_sid} was already gone — treating as terminated")
        except Exception:
            logger.exception(f"Error terminating LiveKit call {call_sid}")
            return False
        return True

    async def _list_outbound_trunks(self) -> list:
        async with self._client() as lk:
            resp = await lk.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest())
        return list(resp.items)

    async def resolve_outbound_trunk_id(self) -> str:
        name = CONFIG.LIVEKIT_SIP_OUTBOUND_TRUNK_NAME
        if not name:
            raise OutboundTrunkError("LIVEKIT_SIP_OUTBOUND_TRUNK_NAME is not configured")
        try:
            trunks = await self._list_outbound_trunks()
        except Exception as e:
            raise OutboundTrunkError(f"LiveKit is unreachable while listing outbound trunks: {e}") from e
        try:
            match = unique_named(trunks, name)
        except SipRouteChangedError as exc:
            raise OutboundTrunkError(str(exc)) from exc
        if match is None:
            available = ", ".join(sorted(t.name for t in trunks)) or "none"
            raise OutboundTrunkError(f"LiveKit has no trunk named {name!r} (available: {available})")
        return match.sip_trunk_id

    async def _create_sip_participant(
        self,
        trunk_id: str,
        room_name: str,
        to_number: str,
        identity: str,
        name: str,
        from_number: str | None,
        action: str,
        wait_for_answer: bool,
    ) -> bool:
        participant = api.CreateSIPParticipantRequest(
            sip_trunk_id=trunk_id,
            sip_call_to=to_number,
            room_name=room_name,
            participant_identity=identity,
            participant_name=name,
            max_call_duration=MAX_OUTBOUND_CALL,
        )
        if wait_for_answer:
            participant.wait_until_answered = True
            participant.ringing_timeout = TRANSFER_RING_TIMEOUT
        if from_number is not None:
            participant.sip_number = from_number
        try:
            async with self._client() as lk:
                await lk.sip.create_sip_participant(participant)
            logger.info(f"LiveKit {action}: {identity} joined room {room_name} (to {to_number})")
            return True
        except (TimeoutError, ClientConnectionError, ClientPayloadError, DecodeError, TwirpError) as e:
            if not wait_for_answer and (not isinstance(e, TwirpError) or e.status >= 500):
                raise DialAcknowledgementLost() from e
            logger.warning(f"LiveKit {action} failed in room {room_name}: {e}")
            return False
        except Exception:
            logger.exception(f"Error during LiveKit {action} to {to_number} in room {room_name}")
            return False

    async def _dial_sip_participant(
        self,
        room_name: str,
        to_number: str,
        identity: str,
        name: str,
        action: str,
        from_number: str | None,
        trunk_id: str | None,
        wait_for_answer: bool,
    ) -> bool:
        if bad := looks_like_bad_destination(to_number):
            logger.warning(f"Refusing LiveKit {action} to disallowed destination {to_number} ({bad})")
            return False

        call = {
            "room_name": room_name,
            "to_number": to_number,
            "identity": identity,
            "name": name,
            "from_number": from_number,
            "action": action,
            "wait_for_answer": wait_for_answer,
        }

        if trunk_id is None:
            trunk_id = await self.resolve_outbound_trunk_id()
        return await self._create_sip_participant(trunk_id=trunk_id, **call)

    async def _room_has_participants(self, room_name: str) -> bool:
        try:
            async with self._client() as lk:
                res = await lk.room.list_participants(api.ListParticipantsRequest(room=room_name))
        except TwirpError as e:
            return e.code != ROOM_ALREADY_GONE
        except Exception:
            logger.exception(f"Error listing participants in {room_name}")
            return True
        return bool(res.participants)

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        if not await self._room_has_participants(call_sid):
            logger.info(f"Refusing transfer to {to_number}: room {call_sid} is empty — the caller already left")
            return False
        try:
            return await self._dial_sip_participant(
                room_name=call_sid,
                to_number=to_number,
                identity=f"transfer-{to_number}",
                name="Human agent",
                action="transfer",
                from_number=None,
                trunk_id=None,
                wait_for_answer=True,
            )
        except OutboundTrunkError as e:
            logger.warning(f"Cannot transfer: {e}")
            return False

    async def dial_outbound(self, room_name: str, to_number: str, from_number: str, trunk_id: str | None) -> bool:
        return await self._dial_sip_participant(
            room_name=room_name,
            to_number=to_number,
            identity=f"caller-{to_number}",
            name="alloya outbound",
            action="originate outbound call",
            from_number=from_number,
            trunk_id=trunk_id,
            wait_for_answer=False,
        )
