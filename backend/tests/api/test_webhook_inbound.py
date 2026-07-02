import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

from src.api.webhook import handle_media_stream
from src.security.jwt import create_stream_token


def _stream_ws(token: str | None, via: str = "query", draining: bool = False) -> AsyncMock:
    ws = AsyncMock()
    if via == "header":
        ws.headers = {"authorization": f"Bearer {token}"} if token is not None else {}
        ws.query_params = {}
    else:
        ws.headers = {}
        ws.query_params = {"token": token} if token is not None else {}
    event = asyncio.Event()
    if draining:
        event.set()
    ws.app.state.shutdown_event = event
    return ws


async def test_media_stream_rejects_missing_token():
    ws = _stream_ws(None)
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 1008  # WS_1008_POLICY_VIOLATION


async def test_media_stream_rejects_invalid_token():
    ws = _stream_ws("not.a.valid.token")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_token_for_different_call():
    other_call_id = uuid4()
    ws = _stream_ws(create_stream_token(other_call_id))
    await handle_media_stream(uuid4(), ws)  # path call_id != token call_id
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_passes_auth_gate_with_valid_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id))
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 4004


async def test_media_stream_accepts_bearer_header_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), via="header")
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()  # passed auth via Authorization header


async def test_media_stream_rejects_header_token_for_different_call():
    ws = _stream_ws(create_stream_token(uuid4()), via="header")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_while_draining():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), draining=True)
    await handle_media_stream(call_id, ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 1013  # WS_1013_TRY_AGAIN_LATER
