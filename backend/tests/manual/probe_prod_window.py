import argparse
import asyncio
import logging
import sys

from livekit import api
from tests.manual.probe_concurrency import _run as run_probe

from src.infrastructure.livekit import livekit_api

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("probe_prod_window")

PLATFORM_INBOUND_TRUNK_NAME = "exolve-inbound"
LOOPBACK_RANGES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Maintenance-window capacity probe: widen the platform inbound trunk to admit a loopback INVITE, "
            "run the concurrency probe, then restore the trunk exactly. Refuses to start while any room is live."
        )
    )
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--called", default=None)
    parser.add_argument("--sip-address", default="livekit-sip:5060")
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


async def _run(args: argparse.Namespace) -> int:
    live = await _live_rooms()
    if live:
        raise SystemExit(f"refusing to touch the trunk: {len(live)} room(s) live: {live}")

    trunk = await _platform_trunk()
    original = list(trunk.allowed_addresses)
    logger.warning(f"window OPEN: trunk {trunk.sip_trunk_id} allowed={original} → +{LOOPBACK_RANGES}")
    widened = await _set_allowed(trunk.sip_trunk_id, original + LOOPBACK_RANGES)
    logger.info(f"trunk now allows {widened}")
    try:
        probe_args = argparse.Namespace(
            called=args.called,
            sip_address=args.sip_address,
            concurrency=args.concurrency,
            caller="+70000000002",
            hold_seconds=45,
        )
        return await run_probe(probe_args)
    finally:
        restored = await _set_allowed(trunk.sip_trunk_id, original)
        if restored == original:
            logger.warning(f"window CLOSED: trunk restored to {restored}")
        else:
            logger.error(f"RESTORE MISMATCH: trunk allows {restored}, expected {original} — fix by hand now")


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_parse_args())))
