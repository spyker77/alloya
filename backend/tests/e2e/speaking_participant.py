import array
import asyncio
import contextlib
import math
import struct
import subprocess

import httpx2
from livekit import api, rtc

from src.config import CONFIG

SAMPLE_RATE = 8000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000


def tone_pcm(seconds: float, hz: int, amplitude: int = 12000) -> bytes:
    total = int(SAMPLE_RATE * seconds)
    return b"".join(
        struct.pack("<h", int(amplitude * math.sin(2 * math.pi * hz * n / SAMPLE_RATE))) for n in range(total)
    )


def speech_like_pcm(ms: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    out = bytearray()
    for i in range(int(sample_rate * ms / 1000)):
        t = i / sample_rate
        envelope = 0.5 * (1 + math.sin(2 * math.pi * 5 * t))
        sample = 6000 * envelope * (math.sin(2 * math.pi * 120 * t) + 0.6 * math.sin(2 * math.pi * 700 * t)) / 2
        out += struct.pack("<h", max(-32768, min(32767, int(sample))))
    return bytes(out)


def speech_pcm(text: str, sample_rate: int = SAMPLE_RATE) -> bytes:
    resp = httpx2.post(
        "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize",
        headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
        data={
            "text": text,
            "lang": "ru-RU",
            "voice": "filipp",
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


def tone_energy_ratio(pcm_bytes: bytes, hz: int, sample_rate: int = SAMPLE_RATE) -> float:
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) // 2 * 2])

    window = sample_rate
    coeff = 2.0 * math.cos(2.0 * math.pi * round(hz * window / sample_rate) / window)
    best = 0.0
    for start in range(0, len(samples) - window + 1, window):
        total = 0.0
        s1 = 0.0
        s2 = 0.0
        for x in samples[start : start + window]:
            total += float(x) * x
            s0 = x + coeff * s1 - s2
            s2 = s1
            s1 = s0
        if total <= 0.0:
            continue
        power = s1 * s1 + s2 * s2 - coeff * s1 * s2
        best = max(best, power / (total * window / 2.0))
    return best


@contextlib.asynccontextmanager
async def speaking_participant(livekit_url: str, api_key: str, api_secret: str, room_name: str, identity: str):
    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True))
        .to_jwt()
    )
    source = rtc.AudioSource(SAMPLE_RATE, 1)
    track = rtc.LocalAudioTrack.create_audio_track(f"{identity}-audio", source)
    room = rtc.Room()

    async def _stream(pcm: bytes) -> None:
        frame_bytes = SAMPLES_PER_FRAME * 2
        for start in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
            chunk = pcm[start : start + frame_bytes]
            await source.capture_frame(rtc.AudioFrame(chunk, SAMPLE_RATE, 1, SAMPLES_PER_FRAME))
        await source.wait_for_playout()  # capture_frame only queues; leaving the room here would cut the tail off

    async def say(seconds: float, hz: int) -> None:
        await _stream(tone_pcm(seconds, hz))

    async def say_text(text: str, trailing_silence_s: float = 1.2) -> None:
        await say_pcm(speech_pcm(text), trailing_silence_s)

    async def say_pcm(pcm: bytes, trailing_silence_s: float = 1.2) -> None:
        await _stream(pcm + b"\x00" * int(SAMPLE_RATE * trailing_silence_s) * 2)

    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(source.aclose)
        stack.push_async_callback(room.disconnect)
        await room.connect(livekit_url, token, options=rtc.RoomOptions(auto_subscribe=False))
        await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )
        await asyncio.sleep(0.5)  # let the publication propagate before the caller starts listening
        say.text = say_text
        say.pcm = say_pcm  # attribute, not a tuple: 16 existing callers do `as say: await say(...)`
        yield say
