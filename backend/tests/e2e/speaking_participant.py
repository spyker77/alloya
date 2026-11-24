import array
import asyncio
import collections
import contextlib
import logging
import math
import re
import struct
import subprocess
import time

import httpx2
from livekit import api, rtc

from src.config import CONFIG
from tests.e2e.audio import FRAME_MS, SAMPLE_RATE, attenuate, mix, rms

__all__ = [
    "CALLER_SPEED",
    "CALLER_VOICE",
    "CARRIER_ECHO_DELAY_MS",
    "CARRIER_ECHO_GAIN",
    "SAMPLE_RATE",
    "decode_channel_to_pcm",
    "decode_to_pcm",
    "recording_channels",
    "speaking_participant",
    "speech_pcm",
    "tone_pcm",
]

logger = logging.getLogger(__name__)

SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = SAMPLES_PER_FRAME * 2
SILENT_FRAME = b"\x00" * FRAME_BYTES
CARRIER_ECHO_GAIN = 0.5
CARRIER_ECHO_DELAY_MS = 120
TONE_FREQUENCY_TOLERANCE_HZ = 2
CALLER_VOICE = "filipp"
CALLER_SPEED = 1.0


def tone_pcm(seconds: float, hz: int, amplitude: int = 12000) -> bytes:
    total = int(SAMPLE_RATE * seconds)
    return b"".join(
        struct.pack("<h", int(amplitude * math.sin(2 * math.pi * hz * n / SAMPLE_RATE))) for n in range(total)
    )


def speech_pcm(text: str, sample_rate: int, voice: str, speed: float) -> bytes:
    resp = httpx2.post(
        "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize",
        headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
        data={
            "text": text,
            "lang": "ru-RU",
            "voice": voice,
            "speed": str(speed),
            "format": "lpcm",
            "sampleRateHertz": "48000",
            "folderId": CONFIG.YANDEX_FOLDER_ID,
        },
        timeout=30,
    )
    resp.raise_for_status()
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le", "-ar", "48000", "-ac", "1",
           "-i", "-", "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-"]  # fmt: skip
    proc = subprocess.run(cmd, input=resp.content, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg: {proc.stderr.decode(errors='ignore')[:200]}")
    return proc.stdout


def decode_to_pcm(audio_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            "pipe:1",
        ],
        input=audio_bytes,
        capture_output=True,
        timeout=60,
    )
    result.check_returncode()
    return result.stdout


def decode_channel_to_pcm(audio_bytes: bytes, channel: int, sample_rate: int) -> bytes:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-af",
            f"pan=mono|c0=c{channel}",
            "-f",
            "s16le",
            "-ar",
            str(sample_rate),
            "pipe:1",
        ],
        input=audio_bytes,
        capture_output=True,
        timeout=60,
    )
    result.check_returncode()
    return result.stdout


def recording_channels(audio_bytes: bytes) -> int:
    described = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", "pipe:0", "-f", "null", "-"],
        input=audio_bytes,
        capture_output=True,
        timeout=60,
    ).stderr.decode()
    layout = re.search(r"Audio: [^,]+, \d+ Hz, (mono|stereo)", described)
    return {"mono": 1, "stereo": 2}[layout.group(1)] if layout else 0


def tone_energy_ratio(pcm_bytes: bytes, hz: int, sample_rate: int = SAMPLE_RATE) -> float:
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) // 2 * 2])

    window = sample_rate
    coefficients = [
        2.0 * math.cos(2.0 * math.pi * frequency / sample_rate)
        for frequency in range(hz - TONE_FREQUENCY_TOLERANCE_HZ, hz + TONE_FREQUENCY_TOLERANCE_HZ + 1)
    ]
    best = 0.0
    for start in range(0, len(samples) - window + 1, window):
        chunk = samples[start : start + window]
        total = sum(float(x) * x for x in chunk)
        if total <= 0.0:
            continue
        for coeff in coefficients:
            s1 = 0.0
            s2 = 0.0
            for x in chunk:
                s0 = x + coeff * s1 - s2
                s2 = s1
                s1 = s0
            power = s1 * s1 + s2 * s2 - coeff * s1 * s2
            best = max(best, power / (total * window / 2.0))
    return best


class CallerLine:
    def __init__(self, source: rtc.AudioSource, echo_gain: float, echo_delay_ms: int) -> None:
        self._source = source
        self._echo_gain = echo_gain
        self._echo_delay = echo_delay_ms / 1000
        self._outgoing: collections.deque[bytes] = collections.deque()
        self._echo: collections.deque[tuple[float, bytes]] = collections.deque()
        self._pending_voiced_echo = 0
        self._drained = asyncio.Event()
        self._drained.set()
        self.heard: list[tuple[float, float]] = []
        self.heard_pcm: list[tuple[float, bytes]] = []
        self.echoed_frames = 0
        self.subscribed_at: float | None = None
        self.peak_rms = 0.0

    def enqueue(self, pcm: bytes) -> None:
        for start in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
            self._outgoing.append(pcm[start : start + FRAME_BYTES])
        self._drained.clear()

    async def drained(self) -> None:
        await self._drained.wait()

    def pending_frames(self) -> int:
        return len(self._outgoing)

    def hear(self, pcm: bytes) -> None:
        now = time.monotonic()
        level = rms(pcm)
        self.peak_rms = max(self.peak_rms, level)
        self.heard.append((now, level))
        self.heard_pcm.append((now, pcm))
        if self._echo_gain > 0:
            echo = attenuate(pcm, self._echo_gain)
            if echo != SILENT_FRAME:
                self._pending_voiced_echo += 1
            if self._pending_voiced_echo:
                self._echo.append((now + self._echo_delay, echo))

    def describe(self) -> str:
        return (
            f"subscribed={self.subscribed_at is not None} heard_frames={len(self.heard)} "
            f"peak_rms={self.peak_rms:.0f} echoed_frames={self.echoed_frames}"
        )

    async def pace(self) -> None:
        while True:
            frame = self._outgoing.popleft() if self._outgoing else SILENT_FRAME
            now = time.monotonic()
            if self._echo and self._echo[0][0] <= now:
                _, echo = self._echo.popleft()
                if echo != SILENT_FRAME:
                    frame = mix(frame, echo)
                    self.echoed_frames += 1
                    self._pending_voiced_echo -= 1
                    if not self._pending_voiced_echo:
                        self._echo.clear()
            await self._source.capture_frame(rtc.AudioFrame(frame, SAMPLE_RATE, 1, SAMPLES_PER_FRAME))
            if not self._outgoing:
                self._drained.set()


@contextlib.asynccontextmanager
async def speaking_participant(
    livekit_url: str,
    api_key: str,
    api_secret: str,
    room_name: str,
    identity: str,
    echo_gain: float = 0.0,
    echo_delay_ms: int = 0,
):
    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True))
        .to_jwt()
    )
    source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=FRAME_MS)
    track = rtc.LocalAudioTrack.create_audio_track(f"{identity}-audio", source)
    room = rtc.Room()
    line = CallerLine(source, echo_gain, echo_delay_ms)
    listeners: set[asyncio.Task] = set()

    async def listen(remote: rtc.RemoteAudioTrack) -> None:
        stream = rtc.AudioStream(remote, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=FRAME_MS)
        async with contextlib.aclosing(stream):
            async for event in stream:
                line.hear(bytes(event.frame.data))

    @room.on("track_subscribed")
    def _on_track(remote, publication, participant):
        logger.info(f"{identity}: subscribed to {participant.identity} track kind={remote.kind}")
        if remote.kind == rtc.TrackKind.KIND_AUDIO and participant.identity != identity:
            line.subscribed_at = time.monotonic()
            listeners.add(asyncio.ensure_future(listen(remote)))

    async def say(seconds: float, hz: int) -> None:
        await say_pcm(tone_pcm(seconds, hz), trailing_silence_s=0.0)

    async def say_text(text: str, trailing_silence_s: float = 1.2) -> None:
        await say_pcm(speech_pcm(text, SAMPLE_RATE, CALLER_VOICE, CALLER_SPEED), trailing_silence_s)

    async def say_pcm(pcm: bytes, trailing_silence_s: float = 1.2) -> None:
        line.enqueue(pcm + b"\x00" * int(SAMPLE_RATE * trailing_silence_s) * 2)
        await line.drained()

    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(source.aclose)
        stack.push_async_callback(room.disconnect)
        await room.connect(livekit_url, token, options=rtc.RoomOptions(auto_subscribe=True))
        await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )
        pacer = asyncio.ensure_future(line.pace())

        async def stop_tasks() -> None:
            logger.info(f"{identity}: leaving — {line.describe()}")
            for task in (pacer, *listeners):
                task.cancel()
            await asyncio.gather(pacer, *listeners, return_exceptions=True)

        stack.push_async_callback(stop_tasks)
        await asyncio.sleep(0.5)
        say.text = say_text
        say.pcm = say_pcm
        say.line = line
        yield say
