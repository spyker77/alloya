import asyncio
import sys
from pathlib import Path

from src.handlers.call_helpers.telephony.livekit_bridge import REJECTION_ASSET, REJECTION_LINE, SAMPLE_RATE
from src.infrastructure.speechkit import TTS_ANSWER_TIMEOUT_SECONDS, synthesize_injected_line

REJECTION_VOICE = "marina"


async def main() -> int:
    pcm = await synthesize_injected_line(
        REJECTION_LINE,
        REJECTION_VOICE,
        "neutral",
        SAMPLE_RATE,
        TTS_ANSWER_TIMEOUT_SECONDS,
    )
    Path(REJECTION_ASSET).write_bytes(pcm)
    seconds = len(pcm) / 2 / SAMPLE_RATE
    print(f"wrote {REJECTION_ASSET}: {len(pcm)} bytes ({seconds:.1f}s @ {SAMPLE_RATE} Hz PCM16)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
