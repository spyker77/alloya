import asyncio
import base64
import contextlib
import logging
import time
from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2
import orjson
import websockets
from livekit import api, rtc

from src.config import CONFIG
from src.handlers.call_helpers.audio_denoise import build_noise_suppressor
from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin
from src.handlers.call_helpers.telephony.livekit_signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, compute_signature

logger = logging.getLogger(__name__)


SAMPLE_RATE = 8000  # mulaw 8k — call.py's media-stream contract and the SIP G.711 source
FRAME_MS = 20  # 160-sample frames; matches the provider's 20ms chunk so call.py's timestamp math holds
SIP_WAIT_TIMEOUT = 30.0  # free the room if no SIP caller joins (failed/abandoned call)
WS_OPEN_TIMEOUT = 10.0  # explicit bound on the media-stream WS handshake (was the websockets 10s default)

ATTR_CALLER = "sip.phoneNumber"
ATTR_CALLED = "sip.trunkPhoneNumber"
ATTR_CALL_ID = "sip.callID"

TRACK_CALLER = "caller"
TRACK_OPERATOR = "operator"


def _is_sip_participant(p: rtc.RemoteParticipant) -> bool:
    return p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP


def start_event(stream_id: str) -> dict:
    return {"event": "start", "stream_id": stream_id}


def mark_name(msg: dict) -> str:
    return msg.get("mark", {}).get("name", "")


def mark_echo_event(name: str) -> dict:
    return {"event": "mark", "name": name}


def encode_media_for_ws(pcm_8k: bytes, track: str) -> dict:
    return {"media": {"payload": base64.b64encode(lin2ulaw(pcm_8k)).decode(), "track": track}}


def decode_media_from_ws(msg: dict) -> bytes | None:
    media = msg.get("media")
    if not (isinstance(media, dict) and media.get("payload")):
        return None
    return ulaw2lin(base64.b64decode(media["payload"]))


def build_inbound_request(caller: str, called: str, session_id: str) -> tuple[bytes, dict[str, str]]:
    body = orjson.dumps({"caller": caller, "called": called, "session_id": session_id})
    headers = {"Content-Type": "application/json"}
    if CONFIG.LIVEKIT_WEBHOOK_SECRET:
        ts = str(int(time.time()))
        headers[TIMESTAMP_HEADER] = ts
        headers[SIGNATURE_HEADER] = compute_signature(CONFIG.LIVEKIT_WEBHOOK_SECRET, ts, body)
    return body, headers


def split_stream_token(ws_url: str) -> tuple[str, str]:
    # Move the media-stream token out of the URL so it's sent as a header (kept out of access logs).
    parts = urlsplit(ws_url)
    query = dict(parse_qsl(parts.query))
    token = query.pop("token", "")
    return urlunsplit(parts._replace(query=urlencode(query))), token


async def fetch_media_stream_url(caller: str, called: str, session_id: str) -> tuple[str, str]:
    body, headers = build_inbound_request(caller, called, session_id)
    async with httpx2.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{CONFIG.PUBLIC_BASE_URL.rstrip('/')}/api/webhook/call/attach",
            content=body,
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()
    return data["call_id"], data["ws_url"]


async def report_disposition(call_id: str, disconnect_reason: int) -> None:
    body = orjson.dumps({"call_id": call_id, "disconnect_reason": disconnect_reason})
    headers = {"Content-Type": "application/json"}
    if CONFIG.LIVEKIT_WEBHOOK_SECRET:
        ts = str(int(time.time()))
        headers[TIMESTAMP_HEADER] = ts
        headers[SIGNATURE_HEADER] = compute_signature(CONFIG.LIVEKIT_WEBHOOK_SECRET, ts, body)
    try:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            (
                await client.post(
                    f"{CONFIG.PUBLIC_BASE_URL.rstrip('/')}/api/webhook/call/disposition",
                    content=body,
                    headers=headers,
                )
            ).raise_for_status()
    except Exception:
        logger.warning(f"failed to report disposition for call '{call_id}'")


async def run_bridge(
    room_name: str,
    livekit_url: str,
    api_key: str,
    api_secret: str,
    ws_url: str | None = None,
    match_caller: Callable[[rtc.RemoteParticipant], bool] | None = None,
) -> None:
    if match_caller is None:
        match_caller = _is_sip_participant

    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity("alloya-bridge")
        .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True))
        .to_jwt()
    )

    loop = asyncio.get_running_loop()
    room = rtc.Room()
    source = rtc.AudioSource(SAMPLE_RATE, 1)
    out_track = rtc.LocalAudioTrack.create_audio_track("bridge-audio", source)
    caller_track: asyncio.Future[rtc.RemoteAudioTrack] = loop.create_future()
    operator_track: asyncio.Future[rtc.RemoteAudioTrack] = loop.create_future()
    sip_joined: asyncio.Future = loop.create_future()
    caller_gone = asyncio.Event()
    sip_identity: str | None = None
    dtmf: asyncio.Queue[str] = asyncio.Queue()

    @room.on("track_subscribed")
    def _on_track(track, publication, participant):
        if track.kind != rtc.TrackKind.KIND_AUDIO:
            return
        if not caller_track.done():
            caller_track.set_result(track)  # first audio in the room is the caller; nobody else is here yet
        elif sip_identity and participant.identity != sip_identity and not operator_track.done():
            operator_track.set_result(track)  # a transfer brought a human in — record their side too

    @room.on("participant_connected")
    def _on_participant(participant):
        if match_caller(participant) and not sip_joined.done():
            sip_joined.set_result(participant)

    @room.on("participant_disconnected")
    def _on_disconnect(participant):
        if sip_identity and participant.identity != sip_identity:
            if not any(match_caller(p) for p in room.remote_participants.values()):
                caller_gone.set()  # last human out
            return
        if match_caller(participant):
            caller_gone.set()

    @room.on("sip_dtmf_received")
    def _on_dtmf(d):
        if d.digit:  # IVR keypress -> call.py's dtmf_handler (booking codes, menu navigation)
            dtmf.put_nowait(d.digit)

    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(source.aclose)
        stack.push_async_callback(room.disconnect)
        await room.connect(livekit_url, token, options=rtc.RoomOptions(auto_subscribe=True))
        await room.local_participant.publish_track(
            out_track,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        logger.info(f"bridge joined room '{room_name}' - waiting for the SIP caller")

        # The SIP participant may already be present on connect; otherwise wait (bounded).
        sip = next((p for p in room.remote_participants.values() if match_caller(p)), None)
        if sip is None:
            try:
                sip = await asyncio.wait_for(sip_joined, timeout=SIP_WAIT_TIMEOUT)
            except TimeoutError:
                logger.warning(f"no SIP caller joined '{room_name}' within {SIP_WAIT_TIMEOUT}s; tearing down")
                return
        sip_identity = sip.identity  # pin the ORIGINAL caller; a transferred operator joins as another SIP peer
        caller = sip.attributes.get(ATTR_CALLER, "")
        called = sip.attributes.get(ATTR_CALLED, "")
        logger.info(f"SIP call {sip.attributes.get(ATTR_CALL_ID, '')} caller={caller} called={called} - creating call")

        if ws_url is None:
            try:
                call_id, ws_url = await fetch_media_stream_url(caller=caller, called=called, session_id=room_name)
            except httpx2.HTTPStatusError as e:
                # 503 (no capacity) / 422 (rejected) — release the caller cleanly, don't crash.
                logger.warning(f"inbound webhook rejected '{room_name}' ({e.response.status_code}); tearing down")
                return
            logger.info(f"call {call_id} created; connecting media stream")

        gone = asyncio.ensure_future(caller_gone.wait())
        try:
            done, _ = await asyncio.wait(
                {caller_track, gone},
                timeout=SIP_WAIT_TIMEOUT,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            gone.cancel()
        if caller_track not in done:
            logger.warning(f"no caller audio track in '{room_name}' (caller left or timed out); tearing down")
            return
        track = caller_track.result()

        clean_url, stream_token = split_stream_token(ws_url)
        headers = {"Authorization": f"Bearer {stream_token}"} if stream_token else {}
        ws = await stack.enter_async_context(
            websockets.connect(
                clean_url,
                additional_headers=headers,
                max_size=None,
                open_timeout=WS_OPEN_TIMEOUT,
            )
        )
        await ws.send(orjson.dumps(start_event(room_name)).decode())
        marks: asyncio.Queue[str] = asyncio.Queue()
        playout: asyncio.Queue[bytes | str] = asyncio.Queue()
        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=FRAME_MS)
        await stack.enter_async_context(contextlib.aclosing(stream))
        suppressor = build_noise_suppressor()

        async def room_to_ws() -> None:
            async for ev in stream:
                frame = suppressor.process(bytes(ev.frame.data))
                await ws.send(orjson.dumps(encode_media_for_ws(frame, TRACK_CALLER)).decode())

        async def operator_to_ws() -> None:
            track = await operator_track
            op_stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=FRAME_MS)
            async with contextlib.aclosing(op_stream):
                async for ev in op_stream:
                    await ws.send(orjson.dumps(encode_media_for_ws(bytes(ev.frame.data), TRACK_OPERATOR)).decode())

        async def ws_to_room() -> None:
            async for raw in ws:
                msg = orjson.loads(raw)
                match msg.get("event"):
                    case "media":
                        pcm = decode_media_from_ws(msg)
                        if pcm is not None:
                            playout.put_nowait(pcm)
                    case "clear":  # barge-in: drop queued audio and its not-yet-echoed marks
                        while not playout.empty():
                            playout.get_nowait()
                        source.clear_queue()
                        while not marks.empty():
                            marks.get_nowait()
                    case "mark":
                        playout.put_nowait(mark_name(msg))

        async def room_playout() -> None:
            while True:
                item = await playout.get()
                if isinstance(item, str):
                    await marks.put(item)
                    continue
                await source.capture_frame(rtc.AudioFrame(item, SAMPLE_RATE, 1, len(item) // 2))

        async def echo_marks() -> None:  # echo each mark once its audio has played out
            while True:
                name = await marks.get()
                await source.wait_for_playout()
                await ws.send(orjson.dumps(mark_echo_event(name)).decode())

        async def forward_dtmf() -> None:
            while True:
                digit = await dtmf.get()
                await ws.send(orjson.dumps({"event": "dtmf", "digit": digit}).decode())

        workers = [
            asyncio.create_task(c)
            for c in (
                room_to_ws(),
                operator_to_ws(),
                ws_to_room(),
                room_playout(),
                echo_marks(),
                forward_dtmf(),
            )
        ]
        hangup = asyncio.create_task(caller_gone.wait())
        try:
            done, _ = await asyncio.wait({*workers, hangup}, return_when=asyncio.FIRST_COMPLETED)
            for t in done:  # a worker finishing first because it CRASHED must surface, not look like a hangup
                if t is not hangup and (exc := t.exception()) is not None:
                    logger.warning(f"bridge worker crashed in '{room_name}'", exc_info=exc)
        finally:
            for t in (*workers, hangup):
                t.cancel()
            results = await asyncio.gather(*workers, hangup, return_exceptions=True)
            for r in results:
                if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                    logger.warning(f"bridge worker crashed during teardown in '{room_name}'", exc_info=r)
