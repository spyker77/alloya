from itertools import pairwise
from unittest.mock import AsyncMock, Mock

from src.handlers.call_helpers.messages import revises_transcript
from src.infrastructure.speechkit import BufferedSynthesisUsage, SpeechWord, StreamingSynthesisUsage, SynthesizedSpeech
from src.infrastructure.transcription import ClipTranscriptionUsage


def clip_recognizer(words: tuple[SpeechWord, ...]) -> Mock:
    async def recognize(pcm, rate, usage: ClipTranscriptionUsage):
        if pcm:
            usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield words
        usage.completed = bool(pcm)

    return Mock(side_effect=recognize)


def line_synthesizer(speech: SynthesizedSpeech) -> AsyncMock:
    async def synthesize(text, voice, role, sample_rate, timeout, usage: BufferedSynthesisUsage):
        usage.attempts.append(StreamingSynthesisUsage(len(text), len(speech.data), bool(speech.data)))
        return speech

    return AsyncMock(side_effect=synthesize)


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
