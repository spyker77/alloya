import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from livekit import api
from livekit.api.twirp_client import TwirpError

from src.config import CONFIG
from src.infrastructure.livekit import livekit_api
from src.security.destination_filter import looks_like_bad_destination

logger = logging.getLogger(__name__)

MAX_OUTBOUND_CALL = timedelta(hours=1)
ROOM_ALREADY_GONE = "not_found"  # LiveKit Twirp code when the room no longer exists


class LiveKitControlClient:
    def _api(self) -> api.LiveKitAPI:
        return livekit_api()  # a method (not inlined) so tests can monkeypatch the client's LiveKit API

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

    async def _resolve_outbound_trunk_id(self) -> str | None:
        name = CONFIG.LIVEKIT_SIP_OUTBOUND_TRUNK_NAME
        if not name:
            return None
        try:
            async with self._client() as lk:
                resp = await lk.sip.list_sip_outbound_trunk(api.ListSIPOutboundTrunkRequest())
        except Exception:
            logger.exception("Error listing LiveKit outbound trunks")
            return None
        match = next((t for t in resp.items if t.name == name), None)
        if match is None:
            logger.warning(f"No LiveKit outbound trunk named {name!r}")
            return None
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
    ) -> bool:
        participant = api.CreateSIPParticipantRequest(
            sip_trunk_id=trunk_id,
            sip_call_to=to_number,
            room_name=room_name,
            participant_identity=identity,
            participant_name=name,
            max_call_duration=MAX_OUTBOUND_CALL,
        )
        if from_number is not None:
            participant.sip_number = from_number  # per-tenant caller-ID; left unset -> the trunk's default
        try:
            async with self._client() as lk:
                await lk.sip.create_sip_participant(participant)
            return True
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
        }

        resolved = trunk_id if trunk_id is not None else await self._resolve_outbound_trunk_id()
        if not resolved:
            logger.warning(f"No outbound LiveKit trunk available, cannot {action}")
            return False
        return await self._create_sip_participant(trunk_id=resolved, **call)

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        return await self._dial_sip_participant(
            room_name=call_sid,
            to_number=to_number,
            identity=f"transfer-{to_number}",
            name="Human agent",
            action="transfer",
            from_number=None,  # human transfer presents the trunk's default caller-ID
            trunk_id=None,  # always the shared platform trunk
        )

    async def dial_outbound(self, room_name: str, to_number: str, from_number: str, trunk_id: str | None) -> bool:
        return await self._dial_sip_participant(
            room_name=room_name,
            to_number=to_number,
            identity=f"caller-{to_number}",
            name="alloya outbound",
            action="originate outbound call",
            from_number=from_number,
            trunk_id=trunk_id,
        )
