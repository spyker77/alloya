import logging
import queue
import subprocess
import threading
import time

from src.config import CONFIG
from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.pcm_audio import compute_peaks, pcm16_mix

logger = logging.getLogger(__name__)

FRAME_SECONDS = AUDIO.FRAME_BYTES / (AUDIO.SAMPLE_RATE * 2)


def encode_pcm_to_mp3(pcm_bytes: bytes) -> bytes | None:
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
            "1",
            "-i",
            "pipe:0",
            "-ar",
            str(AUDIO.MP3_OUTPUT_SAMPLE_RATE),
            "-b:a",
            AUDIO.MP3_BITRATE,
            "-metadata",
            f"comment=AI-generated voice call recorded by {CONFIG.PUBLIC_LEGAL_ENTITY_NAME_LATIN}. This audio contains synthetic speech produced by an AI system.",
            "-metadata",
            "artist=аллоя AI Assistant",
            "-f",
            "mp3",
            "pipe:1",
        ],
        input=pcm_bytes,
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0:
        logger.error(f"ffmpeg failed (rc={result.returncode}): {result.stderr.decode(errors='replace')}")
        return None
    return result.stdout


class CallRecorder:
    @staticmethod
    def compute_peaks(pcm_data: bytes | bytearray, num_peaks: int) -> list[float]:
        return compute_peaks(pcm_data, num_peaks)

    def __init__(self):
        self.in_queue: queue.Queue[bytes] = queue.Queue()
        self.out_queue: queue.Queue[bytes] = queue.Queue()
        self._in_buf = bytearray()
        self._out_buf = bytearray()
        self._record_buf = bytearray()
        self._stop_event = threading.Event()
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
        return frame + b"\x00" * (AUDIO.FRAME_BYTES - len(frame))  # a leg that sent nothing contributes silence

    def _write_frame(self) -> None:
        in_frame = self._take_frame(self._in_buf)
        out_frame = self._take_frame(self._out_buf)
        try:
            mixed = pcm16_mix(in_frame, out_frame)
        except Exception:
            mixed = in_frame if in_frame.strip(b"\x00") else out_frame
        self._record_buf.extend(mixed)

    def _advance_timeline(self, elapsed: float) -> None:
        due = int(elapsed / FRAME_SECONDS)
        while len(self._record_buf) // AUDIO.FRAME_BYTES < due:
            self._write_frame()

    def start(self) -> None:
        def _run() -> None:
            started = time.monotonic()

            while not self._stop_event.is_set():
                drained = self._drain_queues()
                self._advance_timeline(time.monotonic() - started)
                if not drained:
                    time.sleep(AUDIO.RECORDER_POLL_INTERVAL)

            self._drain_queues()
            self._advance_timeline(time.monotonic() - started)
            while self._in_buf or self._out_buf:  # audio that did arrive is never dropped, even past the clock
                self._write_frame()

        self._thread = threading.Thread(target=_run, name="CallRecorder", daemon=True)
        self._thread.start()

    def get_offset_ms(self) -> int:
        return len(self._record_buf) // 16  # 8kHz * 2 bytes / 1000

    def enqueue(self, source: AudioSourceEnum, pcm16_bytes: bytes) -> None:
        if not pcm16_bytes:
            return
        if source is AudioSourceEnum.CALLER:
            self.in_queue.put(pcm16_bytes)
            return
        self.out_queue.put(pcm16_bytes)

    def stop_and_get_mp3(self) -> tuple[bytes | None, list[float], float]:
        self._stop_event.set()

        if self._thread:
            self._thread.join(timeout=AUDIO.SHUTDOWN_TIMEOUT)
            if self._thread.is_alive():
                logger.warning("Call recorder thread did not shut down gracefully")

        if not self._record_buf:
            return None, [], 0.0

        peaks = self.compute_peaks(self._record_buf, AUDIO.WAVEFORM_PEAKS)

        pcm_bytes = bytes(self._record_buf)
        self._record_buf.clear()  # free the bytearray while ffmpeg encodes

        duration = len(pcm_bytes) / (AUDIO.SAMPLE_RATE * 2)

        mp3 = encode_pcm_to_mp3(pcm_bytes)
        if mp3 is None:
            return None, peaks, duration

        return mp3, peaks, duration
