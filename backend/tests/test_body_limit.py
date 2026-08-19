import re

import orjson
import pytest
from fastapi import FastAPI, Request
from httpx2 import ASGITransport, AsyncClient
from starlette.responses import JSONResponse

from src.middleware import (
    CALL_LIST_BYTES_PER_CONTACT,
    DEFAULT_MAX_BODY_BYTES,
    MULTIPART_OVERHEAD_BYTES,
    BodySizeLimitMiddleware,
    setup_exception_handlers,
)
from src.schemas.campaign import MAX_CALL_LIST_CONTACTS
from src.services.assistant import MAX_AVATAR_SIZE
from src.services.knowledge import MAX_FILE_SIZE

UPLOAD_LIMIT = 4 * 1024 * 1024
ROUTE_LIMITS = ((re.compile(r"^/api/upload$"), UPLOAD_LIMIT),)


def build_app() -> tuple[FastAPI, list[int], list[str]]:
    consumed: list[int] = []
    entered: list[str] = []

    async def sink(request: Request):
        entered.append(request.url.path)
        body = await request.body()
        consumed.append(len(body))
        return JSONResponse({"read": len(body)})

    app = FastAPI()
    app.post("/api/login")(sink)
    app.post("/api/upload")(sink)
    setup_exception_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware, default_limit=DEFAULT_MAX_BODY_BYTES, route_limits=ROUTE_LIMITS)
    return app, consumed, entered


async def post(app, path: str, body: bytes, chunked: bool):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        if chunked:

            async def stream():
                for start in range(0, len(body), 65536):
                    yield body[start : start + 65536]

            return await client.post(path, content=stream())
        return await client.post(path, content=body)


@pytest.mark.parametrize("chunked", [False, True])
async def test_an_oversized_body_is_refused_before_the_route_reads_it(chunked):
    app, consumed, _entered = build_app()

    response = await post(app, "/api/login", b"x" * (DEFAULT_MAX_BODY_BYTES + 1), chunked)

    assert response.status_code == 413
    assert consumed == []


@pytest.mark.parametrize("chunked", [False, True])
async def test_an_ordinary_request_is_untouched(chunked):
    app, consumed, _entered = build_app()
    body = b"y" * 4096

    response = await post(app, "/api/login", body, chunked)

    assert response.status_code == 200
    assert consumed == [len(body)]


async def test_upload_routes_keep_their_larger_allowance():
    app, consumed, _entered = build_app()
    body = b"z" * (DEFAULT_MAX_BODY_BYTES + 1)

    response = await post(app, "/api/upload", body, chunked=False)

    assert response.status_code == 200
    assert consumed == [len(body)]


async def test_an_upload_past_its_own_allowance_is_still_refused():
    app, consumed, _entered = build_app()

    response = await post(app, "/api/upload", b"z" * (UPLOAD_LIMIT + 1), chunked=False)

    assert response.status_code == 413
    assert consumed == []


async def test_a_lying_content_length_cannot_smuggle_a_large_body():
    app, consumed, _entered = build_app()
    transport = ASGITransport(app=app)

    async def stream():
        for _ in range(40):
            yield b"q" * 65536

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/login", content=stream(), headers={"content-length": "10"})

    assert response.status_code == 413
    assert consumed == []


async def test_a_declared_oversize_body_never_reaches_the_route():
    app, consumed, entered = build_app()

    response = await post(app, "/api/login", b"x" * (DEFAULT_MAX_BODY_BYTES + 1), chunked=False)

    assert response.status_code == 413
    assert entered == []
    assert consumed == []


def test_the_multipart_allowance_is_derived_from_the_file_caps():
    assert MAX_FILE_SIZE + MULTIPART_OVERHEAD_BYTES > MAX_FILE_SIZE
    assert MAX_AVATAR_SIZE + MULTIPART_OVERHEAD_BYTES < MAX_FILE_SIZE
    assert DEFAULT_MAX_BODY_BYTES < MAX_AVATAR_SIZE


async def test_both_reject_paths_speak_the_same_error_shape():
    app, _consumed, _entered = build_app()
    oversize = b"x" * (DEFAULT_MAX_BODY_BYTES + 1)

    declared = await post(app, "/api/login", oversize, chunked=False)
    streamed = await post(app, "/api/login", oversize, chunked=True)

    assert declared.status_code == streamed.status_code == 413
    assert declared.json()["error"]["code"] == "content_too_large"
    assert declared.json()["error"].keys() == streamed.json()["error"].keys()


def test_a_full_campaign_call_list_is_not_refused():
    contact = {"phone": "+79161234567", "name": "Иван Петров", "variables": {"услуга": "окрашивание"}}
    body = orjson.dumps({"name": "Рассылка", "call_list": [contact] * MAX_CALL_LIST_CONTACTS})

    assert len(body) < MAX_CALL_LIST_CONTACTS * CALL_LIST_BYTES_PER_CONTACT
    assert len(body) > DEFAULT_MAX_BODY_BYTES
