from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from sqlalchemy.exc import TimeoutError as PoolTimeout

from src.api.playground import web_call_websocket
from src.enums.websocket import WebSocketCloseEnum


async def test_web_call_websocket_invalid_token(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.playground.authenticate_websocket", AsyncMock(return_value=None))

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == WebSocketCloseEnum.AUTH_FAILED
    assert close_args["reason"] == WebSocketCloseEnum.AUTH_FAILED.reason


async def test_web_call_websocket_assistant_not_found(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket",
        AsyncMock(return_value=test_user.as_auth_context()),
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value=None)
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    mock_websocket.send_json.assert_awaited_once()
    mock_websocket.close.assert_awaited()

    error_payload = mock_websocket.send_json.call_args[0][0]
    assert error_payload["type"] == "error"
    assert "Ассистент не найден" in error_payload["message"]


async def test_web_call_websocket_invokes_handler(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "assistant-config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    handler_instance = MagicMock()
    handler_instance.handle_session = AsyncMock()
    mock_handler_cls = MagicMock(return_value=handler_instance)
    monkeypatch.setattr("src.api.playground.WebCallHandler", mock_handler_cls)

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    mock_handler_cls.assert_called_once()
    handler_instance.handle_session.assert_awaited_once()


async def test_web_call_websocket_handles_disconnect(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    handler_instance = MagicMock()
    handler_instance.handle_session = AsyncMock(side_effect=WebSocketDisconnect())
    monkeypatch.setattr("src.api.playground.WebCallHandler", MagicMock(return_value=handler_instance))

    # Should not raise — disconnect is handled gracefully.
    await web_call_websocket(mock_websocket, assistant_id=uuid4())


async def test_web_call_websocket_handles_exception(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    handler_instance = MagicMock()
    handler_instance.handle_session = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr("src.api.playground.WebCallHandler", MagicMock(return_value=handler_instance))

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    error_call = mock_websocket.send_json.call_args[0][0]
    assert error_call == {
        "type": "error",
        "message": "Звонок прерван из-за технической ошибки. Попробуйте ещё раз",
    }
    mock_websocket.close.assert_any_await(
        code=WebSocketCloseEnum.INTERNAL_ERROR,
        reason=WebSocketCloseEnum.INTERNAL_ERROR.reason,
    )


@pytest.mark.parametrize("failing_stage", ["config", "billing"])
async def test_startup_pool_error_is_internal_and_never_exposes_database_details(
    monkeypatch, mock_websocket, test_user, failing_stage
):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket",
        AsyncMock(return_value=test_user.as_auth_context()),
    )
    error = PoolTimeout("QueuePool timeout; private_database_host SQL SELECT subscriptions")
    monkeypatch.setattr(
        "src.api.playground.CallService.load_assistant_config",
        AsyncMock(side_effect=error) if failing_stage == "config" else AsyncMock(return_value={"id": "config"}),
    )
    if failing_stage == "billing":
        monkeypatch.setattr("src.api.playground.can_workspace_make_calls", AsyncMock(side_effect=error))
    handler = MagicMock()
    monkeypatch.setattr("src.api.playground.WebCallHandler", handler)

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    handler.assert_not_called()
    mock_websocket.send_json.assert_awaited_once_with(
        {
            "type": "error",
            "message": "Звонок прерван из-за технической ошибки. Попробуйте ещё раз",
        }
    )
    mock_websocket.close.assert_any_await(
        code=WebSocketCloseEnum.INTERNAL_ERROR,
        reason=WebSocketCloseEnum.INTERNAL_ERROR.reason,
    )
    assert all(
        call.kwargs.get("code") != WebSocketCloseEnum.BILLING_BLOCKED for call in mock_websocket.close.await_args_list
    )


async def test_web_call_websocket_blocked_when_billing_inactive(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket",
        AsyncMock(return_value=test_user.as_auth_context()),
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))
    monkeypatch.setattr(
        "src.api.playground.can_workspace_make_calls",
        AsyncMock(return_value=(False, "no active subscription")),
    )

    mock_handler_cls = MagicMock()
    monkeypatch.setattr("src.api.playground.WebCallHandler", mock_handler_cls)

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    mock_handler_cls.assert_not_called()  # no Yandex realtime session opened
    error_payload = mock_websocket.send_json.call_args[0][0]
    assert error_payload == {
        "type": "error",
        "message": "Тестирование недоступно: проверьте подписку и баланс.",
    }
    mock_websocket.close.assert_any_await(
        code=WebSocketCloseEnum.BILLING_BLOCKED,
        reason=WebSocketCloseEnum.BILLING_BLOCKED.reason,
    )
