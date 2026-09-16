import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path

import grpc
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from tests.e2e.audio import speech_like_pcm
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc

SILENT_FRAME = b"\x00" * 640
CHUNK_BYTES = len(SILENT_FRAME)
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
AUDIO_MODES = ("silence", "speech")
DEFAULT_CHUNKS = 3
CONTROL_PORT = 9104
SHAPE_PATH = "/shape"


@dataclass(frozen=True)
class SpeechkitShape:
    chunks: int = DEFAULT_CHUNKS
    audio: str = "silence"

    @classmethod
    def from_env(cls) -> "SpeechkitShape":
        return cls(
            chunks=int(os.environ.get("FAKE_SPEECHKIT_CHUNKS", "") or DEFAULT_CHUNKS),
            audio=os.environ.get("FAKE_SPEECHKIT_AUDIO", "silence"),
        ).validated()

    @classmethod
    def parse(cls, payload: dict) -> "SpeechkitShape":
        unknown = set(payload) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown shape fields: {sorted(unknown)}")
        merged = {**asdict(cls.from_env()), **payload}
        return cls(chunks=int(merged["chunks"]), audio=str(merged["audio"])).validated()

    def validated(self) -> "SpeechkitShape":
        if self.chunks < 1:
            raise ValueError(f"chunks must be at least 1, got {self.chunks}")
        if self.audio not in AUDIO_MODES:
            raise ValueError(f"audio must be one of {AUDIO_MODES}, got {self.audio!r}")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


EXPECTED_AUDIO = SILENT_FRAME * SpeechkitShape.from_env().chunks
RETRY_AUDIO_CHUNKS = tuple(value.to_bytes(2, "little") * 160 for value in (1000, 2000, 3000))
DEFAULT_SAMPLE_RATE = 8000

BYTES_BEFORE_PARTIAL = 3200
BYTES_BEFORE_FINAL = 12800
PARTIAL_TEXT = "слушаю вас"
FINAL_TEXT = "слушаю вас внимательно"


def requested_sample_rate(request: tts_pb2.UtteranceSynthesisRequest) -> int:
    rate = request.output_audio_spec.raw_audio.sample_rate_hertz
    return rate if rate > 0 else DEFAULT_SAMPLE_RATE


def synthesized_chunks(request: tts_pb2.UtteranceSynthesisRequest, shape: SpeechkitShape) -> list[bytes]:
    if shape.audio != "speech":
        return [SILENT_FRAME] * shape.chunks
    rate = requested_sample_rate(request)
    total_samples = shape.chunks * CHUNK_BYTES // 2
    voice = speech_like_pcm(total_samples * 1000 // rate + 1, rate)[: total_samples * 2]
    return [voice[i : i + CHUNK_BYTES] for i in range(0, len(voice), CHUNK_BYTES)]


class FakeSynthesizer(tts_service_pb2_grpc.SynthesizerServicer):
    def __init__(self, shape: SpeechkitShape | None = None) -> None:
        self.requests: list[tts_pb2.UtteranceSynthesisRequest] = []
        self.shape = shape or SpeechkitShape.from_env()

    def configure(self, shape: SpeechkitShape) -> None:
        self.shape = shape

    def status(self) -> dict:
        return {"shape": self.shape.as_dict(), "requests": len(self.requests)}

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        chunks = synthesized_chunks(request, self.shape)
        record_spoken(request, chunks, self.shape.audio == "speech")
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


def record_spoken(request: tts_pb2.UtteranceSynthesisRequest, chunks: list[bytes], voiced: bool) -> None:
    if not SPOKEN_LEDGER:
        return
    seconds = sum(len(c) for c in chunks) / 2 / requested_sample_rate(request)
    entry = {"text": request.text, "at": time.time(), "seconds": seconds, "voiced": voiced}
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


def build_control_app(synthesizer: FakeSynthesizer) -> Starlette:
    async def shape(request: Request) -> JSONResponse:
        if request.method == "POST":
            try:
                synthesizer.configure(SpeechkitShape.parse(await request.json()))
            except (ValueError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(synthesizer.status())

    return Starlette(routes=[Route(SHAPE_PATH, shape, methods=["GET", "POST"])])


async def serve(port: int, host: str) -> None:
    if SPOKEN_LEDGER:
        Path(SPOKEN_LEDGER).parent.mkdir(parents=True, exist_ok=True)
        Path(SPOKEN_LEDGER).write_text("", encoding="utf-8")
    server, port, synthesizer = build_server(port, host)
    await server.start()
    control = uvicorn.Server(
        uvicorn.Config(build_control_app(synthesizer), host=host, port=CONTROL_PORT, log_level="warning")
    )
    await asyncio.gather(server.wait_for_termination(), control.serve())


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9103
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    asyncio.run(serve(port, host))
