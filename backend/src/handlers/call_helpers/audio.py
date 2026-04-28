import logging
import queue
import subprocess
import threading
import time

from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.pcm_audio import compute_peaks, pcm16_mix

logger = logging.getLogger(__name__)


class CallRecorder:
    """Records bidirectional call audio into a single MP3 file."""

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

    def start(self):
        def _run():
            shutdown_timeout = time.time() + AUDIO.SHUTDOWN_TIMEOUT

            while not self._stop_event.is_set() or (
                time.time() < shutdown_timeout
                and (self._in_buf or self._out_buf or not self.in_queue.empty() or not self.out_queue.empty())
            ):
                drained = False
                while True:
                    try:
                        block = self.in_queue.get_nowait()
                        if block:
                            self._in_buf.extend(block)
                            drained = True
                    except queue.Empty:
                        break

                while True:
                    try:
                        block = self.out_queue.get_nowait()
                        if block:
                            self._out_buf.extend(block)
                            drained = True
                    except queue.Empty:
                        break

                has_full_frame = len(self._in_buf) >= AUDIO.FRAME_BYTES or len(self._out_buf) >= AUDIO.FRAME_BYTES
                has_remaining_on_stop = self._stop_event.is_set() and (self._in_buf or self._out_buf)

                if has_full_frame or has_remaining_on_stop:
                    if len(self._in_buf) >= AUDIO.FRAME_BYTES:
                        in_frame = bytes(self._in_buf[: AUDIO.FRAME_BYTES])
                        del self._in_buf[: AUDIO.FRAME_BYTES]
                    elif self._stop_event.is_set() and self._in_buf:
                        # Consume all remaining data on shutdown.
                        in_frame = bytes(self._in_buf)
                        self._in_buf.clear()
                    else:
                        in_frame = b""

                    if len(self._out_buf) >= AUDIO.FRAME_BYTES:
                        out_frame = bytes(self._out_buf[: AUDIO.FRAME_BYTES])
                        del self._out_buf[: AUDIO.FRAME_BYTES]
                    elif self._stop_event.is_set() and self._out_buf:
                        out_frame = bytes(self._out_buf)
                        self._out_buf.clear()
                    else:
                        out_frame = b""

                    if not in_frame and not out_frame:
                        continue

                    # Pad to equal length before mixing.
                    if len(in_frame) < AUDIO.FRAME_BYTES:
                        in_frame = in_frame + b"\x00" * (AUDIO.FRAME_BYTES - len(in_frame))
                    if len(out_frame) < AUDIO.FRAME_BYTES:
                        out_frame = out_frame + b"\x00" * (AUDIO.FRAME_BYTES - len(out_frame))

                    try:
                        mixed = pcm16_mix(in_frame, out_frame)
                    except Exception:
                        mixed = in_frame if in_frame.strip(b"\x00") else out_frame

                    self._record_buf.extend(mixed)
                    continue

                if not drained:
                    time.sleep(AUDIO.RECORDER_POLL_INTERVAL)

        self._thread = threading.Thread(target=_run, name="CallRecorder", daemon=True)
        self._thread.start()

    def get_offset_ms(self) -> int:
        # Thread-safe via GIL.
        return len(self._record_buf) // 16  # 8kHz * 2 bytes / 1000

    def enqueue_in(self, pcm16_bytes: bytes):
        if pcm16_bytes:
            self.in_queue.put(pcm16_bytes)

    def enqueue_out(self, pcm16_bytes: bytes):
        if pcm16_bytes:
            self.out_queue.put(pcm16_bytes)

    def stop_and_get_mp3(self) -> tuple[bytes | None, list[float], float]:
        """Stop recording and return (mp3_bytes, peaks, duration_seconds).

        Duration comes from PCM buffer size (ground truth: known sample rate +
        bit depth). Peaks are pre-computed for instant waveform rendering.
        """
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

        mp3_result = subprocess.run(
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
                "comment=AI-generated voice call recorded by OOO Alloya. This audio contains synthetic speech produced by an AI system.",
                "-metadata",
                "artist=Аллоя AI Assistant",
                "-f",
                "mp3",
                "pipe:1",
            ],
            input=pcm_bytes,
            capture_output=True,
            timeout=60,
        )
        if mp3_result.returncode != 0:
            logger.error(f"ffmpeg failed (rc={mp3_result.returncode}): {mp3_result.stderr.decode(errors='replace')}")
            return None, peaks, duration

        return mp3_result.stdout, peaks, duration
