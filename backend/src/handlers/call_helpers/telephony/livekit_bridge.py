import asyncio
import base64
import contextlib
import functools
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import httpx2
import orjson
import websockets
from livekit import api, rtc

from src.config import CONFIG
from src.handlers.call_helpers.audio_denoise import build_noise_suppressor
from src.handlers.call_helpers.caller_vad import APM_CHUNK_MS, CallerVad, VadEvent
from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin
from src.handlers.call_helpers.telephony.livekit_backend import livekit_backend_url
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.utils.webhook_signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, compute_signature

logger = logging.getLogger(__name__)


SAMPLE_RATE = 8000  # mulaw 8k — call.py's media-stream contract and the SIP G.711 source
REJECTION_LINE = "К сожалению, сейчас не можем принять звонок. Пожалуйста, перезвоните позже."
REJECTION_ASSET = str(Path(__file__).parent / "assets" / "rejection_line_8k.pcm")


@functools.cache
def rejection_pcm() -> bytes | None:
    try:
        return Path(REJECTION_ASSET).read_bytes()
    except OSError:
        logger.warning("rejection asset missing — a refused caller will hear a silent teardown")
        return None


FRAME_MS = 20  # 160-sample frames; matches the provider's 20ms chunk so call.py's timestamp math holds
SIP_WAIT_TIMEOUT = 30.0  # free the room if no SIP caller joins (failed/abandoned call)
WS_OPEN_TIMEOUT = 10.0  # explicit bound on the media-stream WS handshake (was the websockets 10s default)
WS_CLOSE_CALLER_LEFT = 1000
WS_CLOSE_MEDIA_LOST = 4001


def bridge_close_code(clean_end: bool) -> int:
    return WS_CLOSE_CALLER_LEFT if clean_end else WS_CLOSE_MEDIA_LOST


ATTR_CALLER = "sip.phoneNumber"
ATTR_CALLED = "sip.trunkPhoneNumber"
ATTR_CALL_ID = "sip.callID"

DTMF_CODES = {**{str(d): d for d in range(10)}, "*": 10, "#": 11}  # RFC 4733 event codes
DTMF_INTERTONE_GAP_S = 0.25

TRACK_CALLER = "caller"
TRACK_OPERATOR = "operator"


@dataclass(frozen=True)
class MediaStream:
    url: str
    token: str


def _is_sip_participant(p: rtc.RemoteParticipant) -> bool:
    return p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP


def start_event(stream_id: str) -> dict:
    return {"event": "start", "stream_id": stream_id, "voice_events": True}


def mark_name(msg: dict) -> str:
    return msg.get("mark", {}).get("name", "")


def mark_echo_event(name: str) -> dict:
    return {"event": "mark", "name": name}


def voice_event(speaking: bool) -> dict:
    return {"event": "voice", "speaking": speaking}


def silence_began_event() -> dict:
    return {"event": "voice_pending"}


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


async def fetch_media_stream(caller: str, called: str, session_id: str) -> tuple[str, MediaStream]:
    body, headers = build_inbound_request(caller, called, session_id)
    async with httpx2.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            livekit_backend_url(CONFIG.LIVEKIT_BACKEND_BASE_URL, "/api/webhook/call/attach"),
            content=body,
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()
    return data["call_id"], MediaStream(url=data["ws_url"], token=data["stream_token"])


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
                    livekit_backend_url(CONFIG.LIVEKIT_BACKEND_BASE_URL, "/api/webhook/call/disposition"),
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
    media_stream: MediaStream | None = None,
) -> None:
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
    conversation_over = asyncio.Event()
    clean_end = False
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
        if _is_sip_participant(participant) and not sip_joined.done():
            sip_joined.set_result(participant)

    @room.on("participant_disconnected")
    def _on_disconnect(participant):
        nonlocal clean_end
        if sip_identity and participant.identity != sip_identity:
            if not operator_track.done():
                return
            still_here = [
                p for p in room.remote_participants.values() if p.identity not in (sip_identity, participant.identity)
            ]
            if not still_here:
                clean_end = True  # the last operator hung up; the AI is gone, so nobody is left to talk to
                conversation_over.set()
            return
        if _is_sip_participant(participant):
            clean_end = True
            conversation_over.set()

    @room.on("disconnected")
    def _on_room_disconnected(reason):
        # INFO, not WARNING: our own delete_room lands here too (reported CLIENT_INITIATED, so the
        # reason cannot tell them apart). call.py owns the one WARNING for a genuine media loss.
        logger.info(f"bridge left room '{room_name}' ({rtc.DisconnectReason.Name(reason)})")
        conversation_over.set()

    @room.on("sip_dtmf_received")
    def _on_dtmf(d):
        if d.digit:  # IVR keypress -> call.py's dtmf_handler (booking codes, menu navigation)
            dtmf.put_nowait(d.digit)

    async def release_stranded_caller() -> None:
        remote = list(room.remote_participants.values())
        if not any(p.identity == sip_identity for p in remote):
            return
        others = [p.identity for p in remote if p.identity != sip_identity]
        if others:
            logger.info(f"bridge is leaving '{room_name}' but {others} can still talk to the caller — room kept")
            return
        logger.warning(f"bridge is leaving '{room_name}' with the caller alone in it — terminating the room")
        with contextlib.suppress(Exception):
            await LiveKitControlClient().terminate_call(room_name)

    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(source.aclose)
        stack.push_async_callback(room.disconnect)
        await room.connect(livekit_url, token, options=rtc.RoomOptions(auto_subscribe=True))
        stack.push_async_callback(release_stranded_caller)
        await room.local_participant.publish_track(
            out_track,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        logger.info(f"bridge joined room '{room_name}' - waiting for the SIP caller")

        # The SIP participant may already be present on connect; otherwise wait (bounded).
        sip = next((p for p in room.remote_participants.values() if _is_sip_participant(p)), None)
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

        if media_stream is None:
            try:
                call_id, media_stream = await fetch_media_stream(
                    caller=caller,
                    called=called,
                    session_id=room_name,
                )
            except httpx2.HTTPStatusError as e:
                # 503 (no capacity) / 422 (rejected) — tell the caller, then release cleanly, don't crash.
                logger.warning(f"inbound webhook rejected '{room_name}' ({e.response.status_code}); tearing down")
                pcm = rejection_pcm()
                if pcm is not None:
                    with contextlib.suppress(Exception):
                        await source.capture_frame(rtc.AudioFrame(pcm, SAMPLE_RATE, 1, len(pcm) // 2))
                        await source.wait_for_playout()
                return
            logger.info(f"call {call_id} created; connecting media stream")

        gone = asyncio.ensure_future(conversation_over.wait())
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

        headers = {"Authorization": f"Bearer {media_stream.token}"}
        ws = await stack.enter_async_context(
            websockets.connect(
                media_stream.url,
                additional_headers=headers,
                max_size=None,
                open_timeout=WS_OPEN_TIMEOUT,
            )
        )
        await ws.send(orjson.dumps(start_event(room_name)).decode())
        marks: asyncio.Queue[str] = asyncio.Queue()
        playout: asyncio.Queue[bytes | str] = asyncio.Queue()
        outbound_dtmf: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=FRAME_MS)
        await stack.enter_async_context(contextlib.aclosing(stream))
        suppressor = build_noise_suppressor()
        caller_vad = CallerVad()
        caller_frames = 0
        started_at = time.monotonic()

        async def room_to_ws() -> None:
            nonlocal caller_frames
            async for ev in stream:
                caller_frames += 1
                frame, voiced = suppressor.process_with_voice(bytes(ev.frame.data))
                await ws.send(orjson.dumps(encode_media_for_ws(frame, TRACK_CALLER)).decode())
                for is_speech in voiced:
                    event = caller_vad.observe(is_speech, APM_CHUNK_MS)
                    if event is VadEvent.SILENCE_STARTED:
                        await ws.send(orjson.dumps(silence_began_event()).decode())
                    elif event is not None:
                        await ws.send(orjson.dumps(voice_event(event is VadEvent.SPEECH_STARTED)).decode())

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
                    case "reset_vad":
                        caller_vad.reset()
                    case "mark":
                        playout.put_nowait(mark_name(msg))
                    case "send_dtmf":
                        for digit in msg.get("digits", ""):
                            if digit in DTMF_CODES:
                                try:
                                    outbound_dtmf.put_nowait(digit)
                                except asyncio.QueueFull:
                                    logger.warning(f"dropping excess outbound DTMF in '{room_name}'")
                                    break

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

        async def publish_dtmf() -> None:
            while True:
                digit = await outbound_dtmf.get()
                await room.local_participant.publish_dtmf(code=DTMF_CODES[digit], digit=digit)
                await asyncio.sleep(DTMF_INTERTONE_GAP_S)

        workers = [
            asyncio.create_task(c)
            for c in (
                room_to_ws(),
                operator_to_ws(),
                ws_to_room(),
                room_playout(),
                echo_marks(),
                forward_dtmf(),
                publish_dtmf(),
            )
        ]
        hangup = asyncio.create_task(conversation_over.wait())
        try:
            done, _ = await asyncio.wait({*workers, hangup}, return_when=asyncio.FIRST_COMPLETED)
            for t in done:  # a worker finishing first because it CRASHED must surface, not look like a hangup
                if t is not hangup and (exc := t.exception()) is not None:
                    logger.warning(f"bridge worker crashed in '{room_name}'", exc_info=exc)
        finally:
            # Media seconds far below wall seconds means the FFI stream went quiet without an EOS.
            wall = time.monotonic() - started_at
            logger.info(
                f"bridge '{room_name}' forwarded {caller_frames} caller frames "
                f"({caller_frames * FRAME_MS / 1000:.1f}s over {wall:.1f}s)"
            )
            for t in (*workers, hangup):
                t.cancel()
            results = await asyncio.gather(*workers, hangup, return_exceptions=True)
            for r in results:
                if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                    logger.warning(f"bridge worker crashed during teardown in '{room_name}'", exc_info=r)
            code = bridge_close_code(clean_end)
            with contextlib.suppress(Exception):
                await ws.close(code=code)
            logger.info(f"bridge '{room_name}' closed the media stream with {code}")
