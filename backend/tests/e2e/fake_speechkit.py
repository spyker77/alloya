import asyncio
import base64
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path

import grpc
import httpx2
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc

from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, speech_like_pcm

SILENT_FRAME = b"\x00" * 640
CHUNK_BYTES = len(SILENT_FRAME)
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
NATIVE_URL = os.environ.get("FAKE_NATIVE_URL", "")
MAX_RECOGNITION_BYTES = 48000 * 2 * 180
AUDIO_MODES = ("silence", "speech")
DEFAULT_CHUNKS = 3
CONTROL_PORT = 9104
SHAPE_PATH = "/shape"


@dataclass(frozen=True)
class SpeechkitShape:
    chunks: int = DEFAULT_CHUNKS
    audio: str = "silence"

    @classmethod
    def parse(cls, payload: dict) -> "SpeechkitShape":
        unknown = set(payload) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown shape fields: {sorted(unknown)}")
        merged = {**asdict(cls()), **payload}
        return cls(chunks=int(merged["chunks"]), audio=str(merged["audio"])).validated()

    def validated(self) -> "SpeechkitShape":
        if self.chunks < 1:
            raise ValueError(f"chunks must be at least 1, got {self.chunks}")
        if self.audio not in AUDIO_MODES:
            raise ValueError(f"audio must be one of {AUDIO_MODES}, got {self.audio!r}")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


EXPECTED_AUDIO = SILENT_FRAME * SpeechkitShape().chunks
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
    voice = speech_like_pcm(total_samples * 1000 // rate + 1, rate, INJECTED_VOICE_HZ)[: total_samples * 2]
    return [voice[i : i + CHUNK_BYTES] for i in range(0, len(voice), CHUNK_BYTES)]


class FakeSynthesizer(tts_service_pb2_grpc.SynthesizerServicer):
    def __init__(self, shape: SpeechkitShape | None = None) -> None:
        self.requests: list[tts_pb2.UtteranceSynthesisRequest] = []
        self.shape = shape or SpeechkitShape()
        self.streaming_requests: list[tts_pb2.StreamSynthesisRequest] = []

    def configure(self, shape: SpeechkitShape) -> None:
        self.shape = shape

    def status(self) -> dict:
        return {"shape": self.shape.as_dict(), "requests": len(self.requests)}

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        chunks = synthesized_chunks(request, self.shape)
        record_spoken(request, chunks, self.shape.audio == "speech", INJECTED_VOICE_HZ)
        for chunk in chunks:
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=chunk))

    async def StreamSynthesis(self, request_iterator, context) -> AsyncIterator[tts_pb2.StreamSynthesisResponse]:
        rate = 24000
        async for request in request_iterator:
            self.streaming_requests.append(request)
            if request.HasField("options"):
                rate = request.options.output_audio_spec.raw_audio.sample_rate_hertz
                continue
            text = request.synthesis_input.text
            if not text:
                continue
            if not NATIVE_URL:
                await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "native synthesis seam is not configured")
            async with httpx2.AsyncClient(timeout=10) as client:
                response = await client.post(f"{NATIVE_URL}/synthesis", json={"text": text})
                response.raise_for_status()
                shape = response.json()["shape"]
                chunk_bytes = rate * 2 * 20 // 1000
                audio = (
                    speech_like_pcm(shape["audio_ms"], rate, REPLY_VOICE_HZ)
                    if shape["audible"]
                    else bytes(rate * 2 * shape["audio_ms"] // 1000)
                )
                wire = tts_pb2.UtteranceSynthesisRequest(
                    text=text,
                    output_audio_spec=tts_pb2.AudioFormatOptions(raw_audio=tts_pb2.RawAudio(sample_rate_hertz=rate)),
                )
                record_spoken(wire, [audio], shape["audible"], REPLY_VOICE_HZ)
                for start in range(0, len(audio), chunk_bytes):
                    if shape["stream_ms"]:
                        await asyncio.sleep(shape["stream_ms"] / 1000)
                    yield tts_pb2.StreamSynthesisResponse(
                        audio_chunk=tts_pb2.AudioChunk(data=audio[start : start + chunk_bytes])
                    )
                response = await client.post(f"{NATIVE_URL}/synthesis", json={"text": text, "completed": True})
                response.raise_for_status()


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


def record_spoken(request: tts_pb2.UtteranceSynthesisRequest, chunks: list[bytes], voiced: bool, voice_hz: int) -> None:
    if not SPOKEN_LEDGER:
        return
    seconds = sum(len(c) for c in chunks) / 2 / requested_sample_rate(request)
    entry = {"text": request.text, "at": time.time(), "seconds": seconds, "voiced": voiced, "voice_hz": voice_hz}
    ledger = Path(SPOKEN_LEDGER)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def alternative_update(text: str) -> stt_pb2.AlternativeUpdate:
    words = [
        stt_pb2.Word(text=word, start_time_ms=index * 100, end_time_ms=(index + 1) * 100)
        for index, word in enumerate(text.split())
    ]
    return stt_pb2.AlternativeUpdate(alternatives=[stt_pb2.Alternative(words=words, text=text)])


class FakeRecognizer(stt_service_pb2_grpc.RecognizerServicer):
    async def RecognizeStreaming(self, request_iterator, context) -> AsyncIterator[stt_pb2.StreamingResponse]:
        received = 0
        rate = DEFAULT_SAMPLE_RATE
        pcm = bytearray()
        sent_partial = False
        sent_final = False
        async for message in request_iterator:
            if message.HasField("session_options"):
                rate = message.session_options.recognition_model.audio_format.raw_audio.sample_rate_hertz
            chunk = getattr(message, "chunk", None)
            data = getattr(chunk, "data", b"") or b""
            received += len(data)
            if received > MAX_RECOGNITION_BYTES:
                await context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "recognition input exceeds seam bound")
            if rate == 24000 and NATIVE_URL:
                pcm.extend(data)
                continue
            if received >= BYTES_BEFORE_PARTIAL and not sent_partial:
                sent_partial = True
                yield stt_pb2.StreamingResponse(partial=alternative_update(PARTIAL_TEXT))
            if received >= BYTES_BEFORE_FINAL and not sent_final:
                sent_final = True
                yield stt_pb2.StreamingResponse(final=alternative_update(FINAL_TEXT))
        if rate == 24000 and NATIVE_URL and pcm:
            async with httpx2.AsyncClient(timeout=10) as client:
                result = await client.post(
                    f"{NATIVE_URL}/recognize",
                    json={
                        "audio": base64.b64encode(pcm).decode(),
                        "sample_rate": rate,
                    },
                )
                result.raise_for_status()
                recognized = result.json()
                text = recognized["text"]
            if text:
                update = alternative_update(text)
                if recognized["words"]:
                    update = stt_pb2.AlternativeUpdate(
                        alternatives=[
                            stt_pb2.Alternative(
                                text=text,
                                words=[
                                    stt_pb2.Word(
                                        text=word["text"], start_time_ms=word["start_ms"], end_time_ms=word["end_ms"]
                                    )
                                    for word in recognized["words"]
                                ],
                            )
                        ]
                    )
                yield stt_pb2.StreamingResponse(final=update)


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
