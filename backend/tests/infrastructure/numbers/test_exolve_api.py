from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest

from src.infrastructure.numbers.exolve_api import NUMBER_BASE_URL, ExolveApi
from src.services.numbers import NumberManagementError, SipAuthenticationError, SipReachabilityError


def _resp(status: int, json_body=None, text: str = "") -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.json = MagicMock(return_value=json_body)
    r.text = text
    r.content = b"{}" if (json_body is not None or text) else b""
    r.raise_for_status = MagicMock()
    return r


def _api(resp=None, exc=None) -> ExolveApi:
    http = MagicMock()
    http.post = AsyncMock(return_value=resp, side_effect=exc)
    return ExolveApi(http, NUMBER_BASE_URL)


async def test_returns_json_on_200():
    assert await _api(_resp(200, {"ok": 1})).post_idempotent("v1/X", {}) == {"ok": 1}


async def test_empty_body_returns_empty_dict():
    assert await _api(_resp(200, None, "")).post_idempotent("v1/X", {}) == {}


async def test_auth_failure_raises_auth_error():
    with pytest.raises(SipAuthenticationError):
        await _api(_resp(401, text="nope")).post_idempotent("v1/X", {})


async def test_client_error_raises_number_management_error():
    with pytest.raises(NumberManagementError):
        await _api(_resp(404, text="missing")).post_non_idempotent("v1/X", {})


async def test_connect_error_is_reachability():
    with pytest.raises(SipReachabilityError):
        await _api(exc=httpx2.ConnectError("down")).post_idempotent("v1/X", {})


async def test_timeout_is_reachability():
    with pytest.raises(SipReachabilityError):
        await _api(exc=httpx2.TimeoutException("slow")).post_non_idempotent("v1/X", {})
