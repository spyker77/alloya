import asyncio
import os
import sys
from collections.abc import AsyncIterator

import grpc
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc

SILENT_FRAME = b"\x00" * 640
CHUNK_COUNT = int(os.environ.get("FAKE_SPEECHKIT_CHUNKS", "3"))
EXPECTED_AUDIO = SILENT_FRAME * CHUNK_COUNT

BYTES_BEFORE_PARTIAL = 3200
BYTES_BEFORE_FINAL = 12800
PARTIAL_TEXT = "слушаю вас"
FINAL_TEXT = "слушаю вас внимательно"


class FakeSynthesizer(tts_service_pb2_grpc.SynthesizerServicer):
    def __init__(self) -> None:
        self.requests: list[tts_pb2.UtteranceSynthesisRequest] = []

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        for _ in range(CHUNK_COUNT):
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=SILENT_FRAME))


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
    server, port, _ = build_server(port, host)
    await server.start()
    await server.wait_for_termination()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9103
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    asyncio.run(serve(port, host))
