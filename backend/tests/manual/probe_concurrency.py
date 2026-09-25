import argparse
import asyncio
import logging
import secrets
import sys
from datetime import timedelta

from livekit import api
from sqlalchemy import func, select

from src.config import CONFIG
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    PhoneNumberStatusEnum,
    SipTransportEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import SIP_ROOM_PREFIX, LiveKitSipTrunkManager
from src.infrastructure.db import db_context
from src.infrastructure.livekit import livekit_api
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.utils.time_utils import utcnow
from tests.e2e.speaking_participant import (
    CALLER_SPEED,
    CALLER_VOICE,
    SAMPLE_RATE,
    speaking_participant,
    speech_pcm,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("probe_concurrency")

QUESTION = "здравствуйте, скажите, пожалуйста, до скольки вы сегодня работаете"
PLATFORM_INBOUND_TRUNK_NAME = "exolve-inbound"
LOOPBACK_RANGES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
WINDOW_HOLD_SECONDS = 45


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dial N simultaneous inbound calls through our own SIP edge and count what survived.",
    )
    parser.add_argument(
        "--called",
        default=None,
        help="Number the calls arrive on, E.164; default: the demo workspace's active number",
    )
    parser.add_argument(
        "--sip-address",
        default="livekit-sip:5060",
        help="Our SIP edge as seen from livekit-sip itself",
    )
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--caller", default="+70000000002")
    parser.add_argument("--hold-seconds", type=int, default=40)
    parser.add_argument(
        "--window",
        action="store_true",
        help="maintenance window: widen the platform inbound trunk to admit the loopback INVITE, probe, restore it exactly; refuses while any room is live",
    )
    return parser.parse_args()


async def _platform_trunk() -> api.SIPInboundTrunkInfo:
    lk = livekit_api()
    try:
        trunks = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())
    finally:
        await lk.aclose()
    trunk = next((t for t in trunks.items if t.name == PLATFORM_INBOUND_TRUNK_NAME), None)
    if trunk is None:
        raise SystemExit(f"no inbound trunk named {PLATFORM_INBOUND_TRUNK_NAME!r}")
    return trunk


async def _live_rooms() -> list[str]:
    lk = livekit_api()
    try:
        rooms = await lk.room.list_rooms(api.ListRoomsRequest())
    finally:
        await lk.aclose()
    return [r.name for r in rooms.rooms]


async def _set_allowed(trunk_id: str, allowed: list[str]) -> list[str]:
    lk = livekit_api()
    try:
        updated = await lk.sip.update_sip_inbound_trunk_fields(trunk_id, allowed_addresses=allowed)
    finally:
        await lk.aclose()
    return list(updated.allowed_addresses)


async def _run_in_window(args: argparse.Namespace) -> int:
    live = await _live_rooms()
    if live:
        raise SystemExit(f"refusing to touch the trunk: {len(live)} room(s) live: {live}")
    trunk = await _platform_trunk()
    original = list(trunk.allowed_addresses)
    logger.warning(f"window OPEN: trunk {trunk.sip_trunk_id} allowed={original} → +{LOOPBACK_RANGES}")
    widened = await _set_allowed(trunk.sip_trunk_id, original + LOOPBACK_RANGES)
    logger.info(f"trunk now allows {widened}")
    try:
        return await _run(argparse.Namespace(**{**vars(args), "hold_seconds": WINDOW_HOLD_SECONDS, "window": False}))
    finally:
        restored = await _set_allowed(trunk.sip_trunk_id, original)
        if restored == original:
            logger.warning(f"window CLOSED: trunk restored to {restored}")
        else:
            logger.error(f"RESTORE MISMATCH: trunk allows {restored}, expected {original} — fix by hand now")


async def _dial(trunk_id: str, called: str, caller: str, room: str) -> None:
    lk = livekit_api()
    try:
        await lk.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                sip_trunk_id=trunk_id,
                sip_call_to=called,
                sip_number=caller,
                room_name=room,
                participant_identity=f"probe-{room}",
                participant_name="probe",
                play_dialtone=False,
            )
        )
    finally:
        await lk.aclose()


async def _caller_rooms() -> set[str]:
    lk = livekit_api()
    try:
        rooms = await lk.room.list_rooms(api.ListRoomsRequest())
    finally:
        await lk.aclose()
    return {r.name for r in rooms.rooms if r.name.startswith(f"{SIP_ROOM_PREFIX}_")}


async def _speak_into(room: str, pcm: bytes) -> bool:
    try:
        async with speaking_participant(
            CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
            CONFIG.LIVEKIT_API_KEY,
            CONFIG.LIVEKIT_API_SECRET,
            room,
            f"probe-voice-{room}",
        ) as say:
            await asyncio.sleep(5)
            await say.pcm(pcm)
        return True
    except Exception as exc:
        logger.warning(f"probe into {room} failed: {exc}")
        return False


async def _counts(called: str, since) -> tuple[int, int, int]:
    async with db_context() as db:
        calls = (
            (await db.execute(select(Call.id).where(Call.called_number == called, Call.created_at >= since)))
            .scalars()
            .all()
        )
        if not calls:
            return 0, 0, 0
        active = (
            await db.execute(
                select(func.count())
                .select_from(CallSession)
                .where(CallSession.call_id.in_(calls), CallSession.status == CallSessionStatusEnum.ACTIVE)
            )
        ).scalar_one()
        answered = (
            await db.execute(
                select(func.count(func.distinct(Message.call_id))).where(
                    Message.call_id.in_(calls), Message.speaker == SpeakerEnum.ASSISTANT
                )
            )
        ).scalar_one()
        ended_ok = (
            await db.execute(select(func.count()).where(Call.id.in_(calls), Call.status == CallStatusEnum.COMPLETED))
        ).scalar_one()
        return active, answered, ended_ok


async def _demo_number() -> str:
    async with db_context() as db:
        number = (
            await db.execute(
                select(PhoneNumber.phone_number)
                .join(Workspace, Workspace.id == PhoneNumber.workspace_id)
                .where(Workspace.slug == DEMO_WORKSPACE_SLUG, PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE)
                .order_by(PhoneNumber.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()
    if number is None:
        raise SystemExit("no active demo number; pass --called")
    return number


async def _run(args: argparse.Namespace) -> int:
    if args.called is None:
        args.called = await _demo_number()
    logger.info(f"calling {args.called}")
    started = utcnow() - timedelta(seconds=5)
    tag = secrets.token_hex(3)
    manager = LiveKitSipTrunkManager()
    trunk_id = await manager.create_outbound_trunk(
        f"probe-loopback-{tag}",
        args.sip_address,
        SipTransportEnum.UDP,
        [args.called],
        None,
        None,
    )
    logger.info(f"probe trunk {trunk_id} → {args.sip_address}")
    try:
        before = await _caller_rooms()
        rooms = [f"probe-{tag}-{i}" for i in range(args.concurrency)]
        results = await asyncio.gather(
            *(_dial(trunk_id, args.called, args.caller, room) for room in rooms),
            return_exceptions=True,
        )
        dial_errors = [r for r in results if isinstance(r, Exception)]
        for exc in dial_errors:
            logger.warning(f"dial failed: {exc}")
        opened: set[str] = set()
        for _ in range(40):
            opened = await _caller_rooms() - before
            if len(opened) >= args.concurrency:
                break
            await asyncio.sleep(1)
        established = 0
        for _ in range(30):
            established, _, _ = await _counts(args.called, started)
            if established >= args.concurrency:
                break
            await asyncio.sleep(1)
        clip = speech_pcm(QUESTION, SAMPLE_RATE, CALLER_VOICE, CALLER_SPEED)
        spoke = sum(await asyncio.gather(*(_speak_into(room, clip) for room in sorted(opened))))
        answered = 0
        for _ in range(args.hold_seconds):
            _, answered, _ = await _counts(args.called, started)
            if answered >= args.concurrency:
                break
            await asyncio.sleep(1)
        logger.warning(
            f"CONCURRENCY {args.concurrency} — dialed {args.concurrency - len(dial_errors)}/{args.concurrency}, "
            f"rooms {len(opened)}/{args.concurrency}, established {established}/{args.concurrency}, "
            f"probes published {spoke}/{args.concurrency}, answered {answered}/{args.concurrency}"
        )
        return 0 if established >= args.concurrency and answered >= args.concurrency else 1
    finally:
        await manager.delete_trunk(trunk_id)
        logger.info(f"probe trunk {trunk_id} deleted")


def main() -> int:
    args = _parse_args()
    return asyncio.run(_run_in_window(args) if args.window else _run(args))


if __name__ == "__main__":
    sys.exit(main())
