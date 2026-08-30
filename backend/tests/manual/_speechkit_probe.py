import io
import wave

SAMPLE_RATE = 8000

CALLER_LINE = "Здравствуйте, я записывался на пятницу, но мне нужно перенести на понедельник."
OPERATOR_LINE = "Да, конечно, я вижу вашу запись. Понедельник в три часа дня вам подойдёт?"


def to_wav(pcm: bytes, channels: int, rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def interleave(left: bytes, right: bytes) -> bytes:
    frames = max(len(left), len(right)) // 2
    left += b"\x00" * (frames * 2 - len(left))
    right += b"\x00" * (frames * 2 - len(right))
    out = bytearray()
    for i in range(frames):
        out += left[i * 2 : i * 2 + 2]
        out += right[i * 2 : i * 2 + 2]
    return bytes(out)


def speech_seconds(pcm: bytes) -> float:
    return len(pcm) / 2 / SAMPLE_RATE
