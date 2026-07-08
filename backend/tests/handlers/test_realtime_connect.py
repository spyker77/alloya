from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.handlers.call_helpers import provider as provider_module
from src.handlers.call_helpers.constants import REALTIME_WS
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
    is_recoverable_provider_error,
    recoverable_error_should_reprompt,
)
from src.handlers.call_helpers.realtime_provider import get_realtime_provider


def test_yandex_realtime_url_honors_config_base(monkeypatch):
    monkeypatch.setattr(CONFIG, "YANDEX_REALTIME_BASE_URL", "ws://127.0.0.1:9101")
    url, headers = get_realtime_provider(DEFAULT_REALTIME_MODEL).connection_params(DEFAULT_REALTIME_MODEL)
    assert url.startswith("ws://127.0.0.1:9101/v1/realtime?model=gpt://")
    assert headers["Authorization"].startswith("Api-Key ")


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

    assert sleeps.await_count == REALTIME_WS.CONNECT_ATTEMPTS - 1  # backoff only between attempts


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


@pytest.mark.parametrize(
    "message",
    [
        "Model called unexpected tool file_search",
        "Invalid request: unmatched tool call with name: end_call",
        "response.create rejected: WAITING_FOR_TOOL_RESULT",
        "INVALID_ARGUMENT: Empty text, internal_id=a06cfe9a&request_id=ai-rt-1a53cf4a&client_request_id=undefined",
    ],
)
def test_observed_benign_grammars_are_recoverable(message):
    assert is_recoverable_provider_error({"message": message}) is True


@pytest.mark.parametrize("error", [{"message": "internal server error"}, {}, {"code": "boom"}])
def test_unknown_errors_stay_fatal(error):
    assert is_recoverable_provider_error(error) is False


@pytest.mark.parametrize(
    ("message", "recoverable", "reprompt"),
    [
        ("INVALID_ARGUMENT: Empty text, internal_id=a06cfe9a", True, True),  # empty model turn → re-prompt
        ("response.create rejected: WAITING_FOR_TOOL_RESULT", True, False),  # in-flow → recover, DON'T re-prompt
        ("Model called unexpected tool file_search", True, False),  # unoffered tool → recover, DON'T re-prompt
        ("internal server error", False, False),  # fatal → neither
    ],
)
def test_only_empty_text_triggers_a_reprompt(message, recoverable, reprompt):
    err = {"message": message}
    assert is_recoverable_provider_error(err) is recoverable
    assert recoverable_error_should_reprompt(err) is reprompt  # grammar lives once in provider.py, not the mixin
