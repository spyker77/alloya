import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import grpc
from tests.e2e.audio import speech_like_pcm
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc

SILENT_FRAME = b"\x00" * 640
CHUNK_BYTES = len(SILENT_FRAME)
CHUNK_COUNT = int(os.environ.get("FAKE_SPEECHKIT_CHUNKS", "3"))
AUDIO_MODE = os.environ.get("FAKE_SPEECHKIT_AUDIO", "silence")
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
EXPECTED_AUDIO = SILENT_FRAME * CHUNK_COUNT
RETRY_AUDIO_CHUNKS = tuple(value.to_bytes(2, "little") * 160 for value in (1000, 2000, 3000))
DEFAULT_SAMPLE_RATE = 8000

BYTES_BEFORE_PARTIAL = 3200
BYTES_BEFORE_FINAL = 12800
PARTIAL_TEXT = "слушаю вас"
FINAL_TEXT = "слушаю вас внимательно"


def requested_sample_rate(request: tts_pb2.UtteranceSynthesisRequest) -> int:
    rate = request.output_audio_spec.raw_audio.sample_rate_hertz
    return rate if rate > 0 else DEFAULT_SAMPLE_RATE


def synthesized_chunks(request: tts_pb2.UtteranceSynthesisRequest) -> list[bytes]:
    if AUDIO_MODE != "speech":
        return [SILENT_FRAME] * CHUNK_COUNT
    rate = requested_sample_rate(request)
    total_samples = CHUNK_COUNT * CHUNK_BYTES // 2
    voice = speech_like_pcm(total_samples * 1000 // rate + 1, rate)[: total_samples * 2]
    return [voice[i : i + CHUNK_BYTES] for i in range(0, len(voice), CHUNK_BYTES)]


class FakeSynthesizer(tts_service_pb2_grpc.SynthesizerServicer):
    def __init__(self) -> None:
        self.requests: list[tts_pb2.UtteranceSynthesisRequest] = []

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        chunks = synthesized_chunks(request)
        record_spoken(request, chunks)
        for chunk in chunks:
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=chunk))


class FaultingSynthesizer(FakeSynthesizer):
    def __init__(self, fail_after: int, failures: int, code: grpc.StatusCode) -> None:
        super().__init__()
        self.fail_after = fail_after
        self.failures = failures
        self.code = code

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        for index, chunk in enumerate(RETRY_AUDIO_CHUNKS):
            if len(self.requests) <= self.failures and index == self.fail_after:
                await context.abort(self.code, "injected synthesis failure")
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=chunk))


def record_spoken(request: tts_pb2.UtteranceSynthesisRequest, chunks: list[bytes]) -> None:
    if not SPOKEN_LEDGER:
        return
    seconds = sum(len(c) for c in chunks) / 2 / requested_sample_rate(request)
    entry = {"text": request.text, "at": time.time(), "seconds": seconds, "voiced": AUDIO_MODE == "speech"}
    ledger = Path(SPOKEN_LEDGER)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def alternative_update(text: str) -> stt_pb2.AlternativeUpdate:
    words = [stt_pb2.Word(text=word) for word in text.split()]
    return stt_pb2.AlternativeUpdate(alternatives=[stt_pb2.Alternative(words=words, text=text)])


class FakeRecognizer(stt_service_pb2_grpc.RecognizerServicer):
    async def RecognizeStreaming(self, request_iterator, context) -> AsyncIterator[stt_pb2.StreamingResponse]:
        received = 0
        sent_partial = False
        sent_final = False
        async for message in request_iterator:
            chunk = getattr(message, "chunk", None)
            received += len(getattr(chunk, "data", b"") or b"")
            if received >= BYTES_BEFORE_PARTIAL and not sent_partial:
                sent_partial = True
                yield stt_pb2.StreamingResponse(partial=alternative_update(PARTIAL_TEXT))
            if received >= BYTES_BEFORE_FINAL and not sent_final:
                sent_final = True
                yield stt_pb2.StreamingResponse(final=alternative_update(FINAL_TEXT))


def build_server(port: int, host: str) -> tuple[grpc.aio.Server, int, FakeSynthesizer]:
    server = grpc.aio.server()
    synthesizer = FakeSynthesizer()
    tts_service_pb2_grpc.add_SynthesizerServicer_to_server(synthesizer, server)
    stt_service_pb2_grpc.add_RecognizerServicer_to_server(FakeRecognizer(), server)
    bound_port = server.add_insecure_port(f"{host}:{port}")
    return server, bound_port, synthesizer


async def serve(port: int, host: str) -> None:
    if SPOKEN_LEDGER:
        Path(SPOKEN_LEDGER).parent.mkdir(parents=True, exist_ok=True)
        Path(SPOKEN_LEDGER).write_text("", encoding="utf-8")
    server, port, _ = build_server(port, host)
    await server.start()
    await server.wait_for_termination()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9103
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    asyncio.run(serve(port, host))
