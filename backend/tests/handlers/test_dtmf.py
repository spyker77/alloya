from unittest.mock import AsyncMock, MagicMock, PropertyMock

from src.enums.telephony import SpeakerEnum


async def test_dtmf_handle_empty_digit(dtmf_handler, mock_provider_ws):
    await dtmf_handler.handle_digit("", mock_provider_ws)

    assert len(dtmf_handler.buffer) == 0


async def test_dtmf_handle_none_digit(dtmf_handler, mock_provider_ws):
    await dtmf_handler.handle_digit(None, mock_provider_ws)

    assert len(dtmf_handler.buffer) == 0


async def test_dtmf_buffer_accumulates(dtmf_handler, mock_provider_ws):
    await dtmf_handler.handle_digit("1", mock_provider_ws)
    await dtmf_handler.handle_digit("2", mock_provider_ws)
    await dtmf_handler.handle_digit("3", mock_provider_ws)

    assert dtmf_handler.buffer == ["1", "2", "3"]


async def test_dtmf_star_key_buffered(dtmf_handler, mock_provider_ws):
    await dtmf_handler.handle_digit("*", mock_provider_ws)

    assert dtmf_handler.buffer == ["*"]


async def test_dtmf_termination_flushes_and_sends(dtmf_handler, mock_call_handler, mock_provider_ws):
    dtmf_handler.buffer = ["1", "2", "3", "4"]

    await dtmf_handler.handle_digit("#", mock_provider_ws)

    assert dtmf_handler.buffer == []
    mock_call_handler.update_call_messages.assert_called_once()
    assert mock_provider_ws.send.call_count >= 1


async def test_dtmf_termination_sends_concatenated_digits(dtmf_handler, mock_call_handler, mock_provider_ws):
    dtmf_handler.buffer = ["1", "2", "*", "9"]

    await dtmf_handler.handle_digit("#", mock_provider_ws)

    message = mock_call_handler.update_call_messages.call_args[0][0]
    assert message.speaker == SpeakerEnum.CALLER
    assert "12*9" in message.content


async def test_dtmf_flush_empty_buffer_noop(dtmf_handler, mock_call_handler, mock_provider_ws):
    await dtmf_handler._flush_buffer(mock_provider_ws)

    mock_call_handler.update_call_messages.assert_not_called()


async def test_dtmf_flush_with_closed_websocket(dtmf_handler, mock_call_handler):
    ws = AsyncMock()
    state_mock = MagicMock()
    state_mock.name = "CLOSED"
    type(ws).state = PropertyMock(return_value=state_mock)

    dtmf_handler.buffer = ["5", "6"]

    await dtmf_handler._flush_buffer(ws)

    mock_call_handler.update_call_messages.assert_called_once()
    ws.send.assert_not_called()
    assert dtmf_handler.buffer == []


async def test_dtmf_termination_with_empty_buffer_is_noop(dtmf_handler, mock_call_handler, mock_provider_ws):
    await dtmf_handler.handle_digit("#", mock_provider_ws)

    mock_call_handler.update_call_messages.assert_not_called()


async def test_dtmf_openai_receives_conversation_item(dtmf_handler, mock_provider_ws):
    dtmf_handler.buffer = ["7"]

    await dtmf_handler._flush_buffer(mock_provider_ws)

    assert mock_provider_ws.send.call_count == 2  # item.create + response.create
