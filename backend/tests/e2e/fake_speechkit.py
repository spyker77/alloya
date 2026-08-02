import base64

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

SILENT_CHUNK = base64.b64encode(b"\x00" * 640).decode()


async def _synthesize(request: Request) -> PlainTextResponse:
    return PlainTextResponse(orjson.dumps({"result": {"audioChunk": {"data": SILENT_CHUNK}}}).decode() + "\n")


def build_app() -> Starlette:
    return Starlette(routes=[Route("/tts/v3/utteranceSynthesis", _synthesize, methods=["POST"])])


if __name__ == "__main__":
    import sys

    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9103
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    uvicorn.run(build_app(), host=host, port=port, log_level="warning")
