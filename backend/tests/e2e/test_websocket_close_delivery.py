from uuid import uuid4

import pytest
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from src.enums.websocket import WebSocketCloseEnum

from .conftest import APP_BASE_URL

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]

WS_BASE_URL = APP_BASE_URL.replace("http", "ws", 1)


async def closed_with(url: str, subprotocols: list[str] | None) -> ConnectionClosed:
    with pytest.raises(ConnectionClosed) as excinfo:
        async with websockets.connect(url, subprotocols=subprotocols) as ws:
            await ws.recv()
    return excinfo.value


async def test_playground_rejects_a_tokenless_client_with_a_readable_code():
    closed = await closed_with(f"{WS_BASE_URL}/api/playground/web-call?assistant_id={uuid4()}", None)

    assert closed.rcvd.code == WebSocketCloseEnum.AUTH_FAILED
    assert closed.rcvd.reason == WebSocketCloseEnum.AUTH_FAILED.reason


async def test_live_monitoring_rejects_an_invalid_token_with_a_readable_code():
    closed = await closed_with(f"{WS_BASE_URL}/api/live/ws", ["access_token.not-a-jwt", "alloya.v1"])

    assert closed.rcvd.code == WebSocketCloseEnum.AUTH_FAILED
    assert closed.rcvd.reason == WebSocketCloseEnum.AUTH_FAILED.reason


async def test_listen_rejects_an_invalid_token_with_a_readable_code():
    closed = await closed_with(f"{WS_BASE_URL}/api/live/ws/listen/{uuid4()}", ["access_token.not-a-jwt", "alloya.v1"])

    assert closed.rcvd.code == WebSocketCloseEnum.AUTH_FAILED


async def test_the_media_stream_still_rejects_the_handshake_itself():
    with pytest.raises(InvalidStatus) as excinfo:
        async with websockets.connect(f"{WS_BASE_URL}/api/webhook/call/{uuid4()}/media-stream"):
            pass

    assert excinfo.value.response.status_code == 403


async def test_retired_demo_viewer_rejects_the_handshake():
    with pytest.raises(InvalidStatus) as excinfo:
        async with websockets.connect(f"{WS_BASE_URL}/api/live/ws/demo/{uuid4()}"):
            pass
    assert excinfo.value.response.status_code == 403
