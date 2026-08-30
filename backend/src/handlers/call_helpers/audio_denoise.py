from webrtc_noise_gain import AudioProcessor

from src.handlers.call_helpers.constants import AUDIO, NOISE_SUPPRESSION
from src.handlers.call_helpers.pcm_audio import resample_pcm16


class NoiseSuppressor:
    # Per-call WebRTC APM noise suppression (+ optional AGC) on the 8k inbound leg. The APM runs at
    # 16k/10 ms and adapts its noise estimate across the call, so it is stateful: one instance per call,
    # frames fed in order. Length-preserving — 8k->16k->8k is count-exact at the 2x ratio, so each 20 ms
    # frame returns byte-for-byte the same size and call.py's frame-timing contract is unchanged.
    def __init__(self, ns_level: int, auto_gain_dbfs: int) -> None:
        self._apm = AudioProcessor(auto_gain_dbfs, ns_level)

    def process(self, pcm8k: bytes) -> bytes:
        return self.process_with_voice(pcm8k)[0]

    def process_with_voice(self, pcm8k: bytes) -> tuple[bytes, list[bool]]:
        up16 = resample_pcm16(pcm8k, AUDIO.SAMPLE_RATE, NOISE_SUPPRESSION.RATE)
        out16 = bytearray()
        voiced: list[bool] = []
        for i in range(0, len(up16), NOISE_SUPPRESSION.CHUNK_BYTES):
            chunk = up16[i : i + NOISE_SUPPRESSION.CHUNK_BYTES]
            if len(chunk) == NOISE_SUPPRESSION.CHUNK_BYTES:
                processed = self._apm.Process10ms(bytes(chunk))
                out16 += processed.audio
                voiced.append(bool(processed.is_speech))
            else:
                out16 += chunk
        return resample_pcm16(bytes(out16), NOISE_SUPPRESSION.RATE, AUDIO.SAMPLE_RATE), voiced


def build_noise_suppressor() -> NoiseSuppressor:
    level = max(0, min(4, NOISE_SUPPRESSION.LEVEL))
    gain = max(0, min(31, NOISE_SUPPRESSION.AUTO_GAIN_DBFS))
    return NoiseSuppressor(level, gain)
