import asyncio
import sys
from collections.abc import AsyncIterator

import grpc
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc

SILENT_FRAME = b"\x00" * 640
CHUNK_COUNT = 3
EXPECTED_AUDIO = SILENT_FRAME * CHUNK_COUNT


class FakeSynthesizer(tts_service_pb2_grpc.SynthesizerServicer):
    def __init__(self) -> None:
        self.requests: list[tts_pb2.UtteranceSynthesisRequest] = []

    async def UtteranceSynthesis(self, request, context) -> AsyncIterator[tts_pb2.UtteranceSynthesisResponse]:
        self.requests.append(request)
        for _ in range(CHUNK_COUNT):
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=SILENT_FRAME))


def build_server(port: int, host: str) -> tuple[grpc.aio.Server, int, FakeSynthesizer]:
    server = grpc.aio.server()
    synthesizer = FakeSynthesizer()
    tts_service_pb2_grpc.add_SynthesizerServicer_to_server(synthesizer, server)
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
