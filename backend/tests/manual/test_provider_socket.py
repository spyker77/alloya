from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import websockets

from src.config import CONFIG
from tests.manual import _provider_socket as provider_module
from tests.manual._provider_socket import REALTIME_WS, connect_realtime_ws, yandex_connection_params


def test_yandex_realtime_url_honors_manual_base(monkeypatch):
    monkeypatch.setattr(provider_module, "YANDEX_REALTIME_BASE_URL", "ws://127.0.0.1:9101")
    url, headers = yandex_connection_params("speech-realtime-max-tts-live")
    assert (
        url
        == f"ws://127.0.0.1:9101/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/speech-realtime-max-tts-live/latest"
    )
    assert headers["Authorization"].startswith("Api-Key ")
    assert headers["x-data-logging-enabled"] == "false"


async def test_connect_retries_transient_failures_then_succeeds(monkeypatch):
    ws = object()
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(url)
        if len(attempts) < REALTIME_WS.CONNECT_ATTEMPTS:
            raise OSError("connection refused")
        return ws

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", AsyncMock())

    assert await connect_realtime_ws("wss://example", {}) is ws
    assert len(attempts) == REALTIME_WS.CONNECT_ATTEMPTS


async def test_connect_raises_after_final_attempt(monkeypatch):
    async def fake_connect(url, **kwargs):
        raise OSError("connection refused")

    sleeps = AsyncMock()
    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", sleeps)

    with pytest.raises(OSError):
        await connect_realtime_ws("wss://example", {})

    assert sleeps.await_count == REALTIME_WS.CONNECT_ATTEMPTS - 1


async def test_connect_does_not_retry_open_timeout(monkeypatch):
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        raise TimeoutError("open timeout")

    sleeps = AsyncMock()
    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", sleeps)

    with pytest.raises(TimeoutError):
        await connect_realtime_ws("wss://example", {})

    assert len(attempts) == 1
    sleeps.assert_not_called()


async def test_connect_does_not_retry_deterministic_rejection(monkeypatch):
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        raise websockets.exceptions.InvalidStatus(SimpleNamespace(status_code=401))

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)

    with pytest.raises(websockets.exceptions.InvalidStatus):
        await connect_realtime_ws("wss://example", {})

    assert len(attempts) == 1


async def test_connect_retries_throttling(monkeypatch):
    ws = object()
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        if len(attempts) < 2:
            raise websockets.exceptions.InvalidStatus(SimpleNamespace(status_code=429))
        return ws

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", AsyncMock())

    assert await connect_realtime_ws("wss://example", {}) is ws
    assert len(attempts) == 2
