import array
import math
import struct

SAMPLE_RATE = 8000
FRAME_MS = 20


def speech_like_pcm(ms: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    out = bytearray()
    for i in range(int(sample_rate * ms / 1000)):
        t = i / sample_rate
        envelope = 0.5 * (1 + math.sin(2 * math.pi * 5 * t))
        sample = 6000 * envelope * (math.sin(2 * math.pi * 120 * t) + 0.6 * math.sin(2 * math.pi * 700 * t)) / 2
        out += struct.pack("<h", max(-32768, min(32767, int(sample))))
    return bytes(out)


def rms(pcm: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def attenuate(pcm: bytes, gain: float) -> bytes:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    return array.array("h", (max(-32768, min(32767, int(s * gain))) for s in samples)).tobytes()


def mix(a: bytes, b: bytes) -> bytes:
    left = array.array("h")
    left.frombytes(a[: len(a) // 2 * 2])
    right = array.array("h")
    right.frombytes(b[: len(b) // 2 * 2])
    n = max(len(left), len(right))
    left.extend([0] * (n - len(left)))
    right.extend([0] * (n - len(right)))
    return array.array("h", (max(-32768, min(32767, x + y)) for x, y in zip(left, right, strict=True))).tobytes()
