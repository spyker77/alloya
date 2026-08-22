import asyncio
import contextlib
import os
import time
import uuid

from livekit import api, rtc

SEQUENCE = "1*#9402"
CODES = {**{str(d): d for d in range(10)}, "*": 10, "#": 11}


def token(key: str, secret: str, room: str, identity: str) -> str:
    return (
        api.AccessToken(key, secret)
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True))
        .to_jwt()
    )


async def main() -> int:
    url = os.environ.get("LIVEKIT_API_URL", "")
    key = os.environ.get("LIVEKIT_API_KEY", "")
    secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not (url and key and secret):
        print("LIVEKIT_API_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET required (run inside the cluster)")
        return 2
    room_name = f"qa-dtmf-{uuid.uuid4().hex[:8]}"
    received: list[tuple[int, str, float]] = []
    all_tones = asyncio.Event()
    receiver_disconnected = asyncio.Event()

    receiver = rtc.Room()

    @receiver.on("sip_dtmf_received")
    def _on_dtmf(d):
        received.append((d.code, d.digit, time.monotonic()))
        if len(received) >= len(SEQUENCE):
            all_tones.set()

    @receiver.on("disconnected")
    def _on_disconnected(reason):
        receiver_disconnected.set()

    sender = rtc.Room()
    await receiver.connect(url, token(key, secret, room_name, "qa-dtmf-receiver"))
    await sender.connect(url, token(key, secret, room_name, "qa-dtmf-sender"))
    print(f"room {room_name}: both participants connected to {url}")

    await asyncio.sleep(3.0)  # the reliable data channel needs a moment after connect
    t0 = time.monotonic()
    for digit in SEQUENCE:
        await sender.local_participant.publish_dtmf(code=CODES[digit], digit=digit)
        await asyncio.sleep(0.25)

    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(all_tones.wait(), timeout=10.0)
    got = [(c, d) for c, d, _ in received]
    want = [(CODES[d], d) for d in SEQUENCE]
    tones_ok = got == want
    latency_ms = int((received[-1][2] - t0) * 1000) if received else -1
    print(f"tones: {'PASS' if tones_ok else 'FAIL'}  got={got} want={want}  last-tone-at={latency_ms}ms")

    await sender.disconnect()
    lk = api.LiveKitAPI(
        url=url.replace("ws://", "http://").replace("wss://", "https://"),
        api_key=key,
        api_secret=secret,
    )
    await lk.room.delete_room(api.DeleteRoomRequest(room=room_name))
    await lk.aclose()
    try:
        await asyncio.wait_for(receiver_disconnected.wait(), timeout=5.0)
        print("room-deleted → disconnected event: PASS (the zombie-fix seam fires on the real server)")
        disc_ok = True
    except TimeoutError:
        print("room-deleted → disconnected event: FAIL (no event within 5s)")
        disc_ok = False
    with contextlib.suppress(Exception):
        await receiver.disconnect()
    return 0 if (tones_ok and disc_ok) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
