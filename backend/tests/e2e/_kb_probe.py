from collections.abc import Iterable
from uuid import UUID

from src.enums.telephony import SpeakerEnum
from src.infrastructure.transcription import ClipTranscriptionUsage, transcribe_clip
from tests.e2e.audio import SAMPLE_RATE
from tests.e2e.turn_tape import line_settled
from tests.manual._spoken import spoken_amounts

QUESTION = "Сколько стоит женская стрижка?"
GROUNDED = ("1500",)
INVENTED = ("ботокс", "наращивани")
HEARD_STEMS = ("сколько",)


def hits(texts: list[str], needles: tuple[str, ...]) -> int:
    count = 0
    for text in texts:
        amounts = spoken_amounts(text) if any(needle.isdecimal() for needle in needles) else set()
        count += any(int(needle) in amounts if needle.isdecimal() else needle in text.lower() for needle in needles)
    return count


def matched_calls(
    messages: Iterable[tuple[UUID, SpeakerEnum, str]],
    speaker: SpeakerEnum,
    needles: tuple[str, ...],
) -> set[UUID]:
    return {call_id for call_id, owner, content in messages if owner == speaker and hits([content], needles)}


async def heard_answer(line, since: float) -> str:
    await line_settled(line, since)
    pcm = b"".join(frame for at, frame in line.heard_pcm if at >= since)
    words = [word.text async for chunk in transcribe_clip(pcm, SAMPLE_RATE, ClipTranscriptionUsage()) for word in chunk]
    return " ".join(words)
