from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from fastapi import WebSocketDisconnect

from src.api.playground import chat_websocket, web_call_websocket


async def test_web_call_websocket_invalid_token(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.playground.authenticate_websocket", AsyncMock(return_value=None))

    await web_call_websocket(mock_websocket, assistant_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == 4001
    assert "Недействительный токен" in close_args["reason"]


async def test_chat_websocket_invalid_token(monkeypatch, mock_websocket):
    monkeypatch.setattr("src.api.playground.authenticate_websocket", AsyncMock(return_value=None))

    await chat_websocket(mock_websocket, assistant_id=uuid4())

    mock_websocket.close.assert_awaited_once()
    close_args = mock_websocket.close.call_args.kwargs
    assert close_args["code"] == 4001
    assert "Недействительный токен" in close_args["reason"]


async def test_web_call_websocket_assistant_not_found(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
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


async def test_chat_websocket_assistant_not_found(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value=None)
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    await chat_websocket(mock_websocket, assistant_id=uuid4())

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


async def test_chat_websocket_invokes_handler(monkeypatch, mock_websocket, test_user):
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
    monkeypatch.setattr("src.api.playground.ChatPlaygroundHandler", mock_handler_cls)

    await chat_websocket(mock_websocket, assistant_id=uuid4())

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

    # Should send error JSON to client.
    error_call = mock_websocket.send_json.call_args[0][0]
    assert error_call["type"] == "error"
    assert "boom" in error_call["message"]


async def test_chat_websocket_handles_disconnect(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    handler_instance = MagicMock()
    handler_instance.handle_session = AsyncMock(side_effect=WebSocketDisconnect())
    monkeypatch.setattr("src.api.playground.ChatPlaygroundHandler", MagicMock(return_value=handler_instance))

    await chat_websocket(mock_websocket, assistant_id=uuid4())


async def test_chat_websocket_handles_exception(monkeypatch, mock_websocket, test_user):
    monkeypatch.setattr(
        "src.api.playground.authenticate_websocket", AsyncMock(return_value=test_user.as_auth_context())
    )
    monkeypatch.setattr("src.api.playground.accept_websocket_with_protocol", AsyncMock())

    mock_call_service = MagicMock()
    mock_call_service.load_assistant_config = AsyncMock(return_value={"id": "config"})
    monkeypatch.setattr("src.api.playground.CallService", MagicMock(return_value=mock_call_service))

    handler_instance = MagicMock()
    handler_instance.handle_session = AsyncMock(side_effect=RuntimeError("session crash"))
    monkeypatch.setattr("src.api.playground.ChatPlaygroundHandler", MagicMock(return_value=handler_instance))

    await chat_websocket(mock_websocket, assistant_id=uuid4())

    error_call = mock_websocket.send_json.call_args[0][0]
    assert error_call["type"] == "error"
    assert "session crash" in error_call["message"]
