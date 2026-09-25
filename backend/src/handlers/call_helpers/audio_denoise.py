from webrtc_noise_gain import AudioProcessor

from src.handlers.call_helpers.constants import AUDIO, NOISE_SUPPRESSION
from src.handlers.call_helpers.pcm_audio import PcmResampler


class NoiseSuppressor:
    def __init__(self, ns_level: int, auto_gain_dbfs: int) -> None:
        self._apm = AudioProcessor(auto_gain_dbfs, ns_level)
        self._up = PcmResampler(AUDIO.SAMPLE_RATE, NOISE_SUPPRESSION.RATE)
        self._down = PcmResampler(NOISE_SUPPRESSION.RATE, AUDIO.SAMPLE_RATE)
        self._pending16 = b""

    def process(self, pcm8k: bytes) -> bytes:
        return self.process_with_voice(pcm8k)[0]

    def process_with_voice(self, pcm8k: bytes) -> tuple[bytes, list[bool]]:
        up16 = self._pending16 + self._up.push(pcm8k)
        out16 = bytearray()
        voiced: list[bool] = []
        cursor = 0
        while cursor + NOISE_SUPPRESSION.CHUNK_BYTES <= len(up16):
            processed = self._apm.Process10ms(bytes(up16[cursor : cursor + NOISE_SUPPRESSION.CHUNK_BYTES]))
            out16 += processed.audio
            voiced.append(bool(processed.is_speech))
            cursor += NOISE_SUPPRESSION.CHUNK_BYTES
        self._pending16 = up16[cursor:]
        return self._down.push(bytes(out16)), voiced


def build_noise_suppressor() -> NoiseSuppressor:
    level = max(0, min(4, NOISE_SUPPRESSION.LEVEL))
    gain = max(0, min(31, NOISE_SUPPRESSION.AUTO_GAIN_DBFS))
    return NoiseSuppressor(level, gain)
