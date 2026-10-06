import logging
import queue
import subprocess
import threading
import time
from dataclasses import dataclass

import numpy as np

from src.config import CONFIG
from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.pcm_audio import compute_peaks, pcm16_mix

logger = logging.getLogger(__name__)

FRAME_SECONDS = AUDIO.FRAME_BYTES / (AUDIO.SAMPLE_RATE * 2)
RECORDING_CHANNELS = 2


@dataclass(frozen=True)
class CallRecording:
    mp3: bytes | None
    peaks: list[float]
    duration: float


def interleave_channels(caller_pcm: bytes, ours_pcm: bytes) -> bytes:
    length = max(len(caller_pcm), len(ours_pcm)) // 2
    tracks = np.zeros((length, RECORDING_CHANNELS), dtype=np.int16)
    for channel, pcm in enumerate((caller_pcm, ours_pcm)):
        samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
        tracks[: len(samples), channel] = samples
    return tracks.tobytes()


def encode_call_recording(caller_pcm: bytes, ours_pcm: bytes) -> bytes | None:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "s16le",
            "-ar",
            str(AUDIO.SAMPLE_RATE),
            "-ac",
            str(RECORDING_CHANNELS),
            "-i",
            "pipe:0",
            "-ar",
            str(AUDIO.MP3_OUTPUT_SAMPLE_RATE),
            "-b:a",
            AUDIO.MP3_BITRATE,
            "-metadata",
            f"comment=AI-generated voice call recorded by {CONFIG.PUBLIC_LEGAL_ENTITY_NAME_LATIN}. This audio contains synthetic speech produced by an AI system. Left channel: the caller. Right channel: the assistant and, after a transfer, the employee.",
            "-metadata",
            "artist=аллоя AI Assistant",
            "-f",
            "mp3",
            "pipe:1",
        ],
        input=interleave_channels(caller_pcm, ours_pcm),
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0:
        logger.error(f"ffmpeg failed (rc={result.returncode}): {result.stderr.decode(errors='replace')}")
        return None
    return result.stdout


class CallRecorder:
    def __init__(self):
        self.in_queue: queue.Queue[bytes] = queue.Queue()
        self.out_queue: queue.Queue[bytes] = queue.Queue()
        self._in_buf = bytearray()
        self._out_buf = bytearray()
        self._caller_track = bytearray()
        self._ours_track = bytearray()
        self._stop_event = threading.Event()
        self._ended_at: float | None = None
        self._thread: threading.Thread | None = None

    def _drain_queues(self) -> bool:
        drained = False
        for source, buf in ((self.in_queue, self._in_buf), (self.out_queue, self._out_buf)):
            while True:
                try:
                    block = source.get_nowait()
                except queue.Empty:
                    break
                if block:
                    buf.extend(block)
                    drained = True
        return drained

    def _take_frame(self, buf: bytearray) -> bytes:
        frame = bytes(buf[: AUDIO.FRAME_BYTES])
        del buf[: AUDIO.FRAME_BYTES]
        return frame + b"\x00" * (AUDIO.FRAME_BYTES - len(frame))

    def _write_frame(self) -> None:
        self._caller_track.extend(self._take_frame(self._in_buf))
        self._ours_track.extend(self._take_frame(self._out_buf))

    def _advance_timeline(self, elapsed: float) -> None:
        due = int(elapsed / FRAME_SECONDS)
        while len(self._caller_track) // AUDIO.FRAME_BYTES < due:
            self._write_frame()

    def start(self) -> None:
        def _run() -> None:
            started = time.monotonic()

            while not self._stop_event.is_set():
                drained = self._drain_queues()
                now = time.monotonic()
                ended_at = self._ended_at
                self._advance_timeline((now if ended_at is None else ended_at) - started)
                if not drained:
                    time.sleep(AUDIO.RECORDER_POLL_INTERVAL)

            self._drain_queues()
            now = time.monotonic()
            ended_at = self._ended_at
            self._advance_timeline((now if ended_at is None else ended_at) - started)
            while self._in_buf or self._out_buf:
                self._write_frame()

        self._thread = threading.Thread(target=_run, name="CallRecorder", daemon=True)
        self._thread.start()

    def get_offset_ms(self) -> int:
        return len(self._caller_track) // 16

    def enqueue(self, source: AudioSourceEnum, pcm16_bytes: bytes) -> None:
        if not pcm16_bytes or self._stop_event.is_set():
            return
        if source is AudioSourceEnum.CALLER:
            self.in_queue.put(pcm16_bytes)
            return
        self.out_queue.put(pcm16_bytes)

    def finish(self) -> None:
        if self._ended_at is None:
            self._ended_at = time.monotonic()

    def stop(self) -> CallRecording:
        self.finish()
        self._stop_event.set()

        if self._thread:
            self._thread.join(timeout=AUDIO.SHUTDOWN_TIMEOUT)
            if self._thread.is_alive():
                logger.warning("Call recorder thread did not shut down gracefully")

        if not self._caller_track:
            return CallRecording(None, [], 0.0)

        caller = bytes(self._caller_track)
        ours = bytes(self._ours_track)
        self._caller_track.clear()
        self._ours_track.clear()

        return CallRecording(
            mp3=encode_call_recording(caller, ours),
            peaks=compute_peaks(pcm16_mix(caller, ours), AUDIO.WAVEFORM_PEAKS),
            duration=len(caller) / (AUDIO.SAMPLE_RATE * 2),
        )
