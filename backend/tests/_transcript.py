from itertools import pairwise
from unittest.mock import Mock

from src.handlers.call_helpers.messages import revises_transcript
from src.infrastructure.speechkit import SpeechWord


def clip_recognizer(words: tuple[SpeechWord, ...]) -> Mock:
    async def recognize(pcm, rate):
        yield words

    return Mock(side_effect=recognize)


def echo_pairs(rows: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    by_call: dict[str, list[tuple[str, str]]] = {}
    for call_id, speaker, content in rows:
        by_call.setdefault(call_id, []).append((speaker, content))
    pairs = []
    for turns in by_call.values():
        for (prev_speaker, prev), (speaker, cur) in pairwise(turns):
            if prev_speaker != speaker:
                continue
            if revises_transcript(prev, cur) or revises_transcript(cur, prev):
                pairs.append((prev, cur))
    return pairs
