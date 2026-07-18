from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    TRANSFER_TO_HUMAN,
)


def test_end_call_to_realtime_format():
    result = END_CALL.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "end_call"
    assert "Завершить звонок" in result["description"]
    assert "прощани" in result["description"].lower()
    assert "разговор завершён" in result["description"]
    assert result["parameters"]["type"] == "object"
    assert result["parameters"]["properties"] == {}
    assert result["parameters"]["additionalProperties"] is False


def test_transfer_to_human_to_realtime_format():
    result = TRANSFER_TO_HUMAN.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "transfer_to_human"
    assert "Перевести звонок" in result["description"]
    assert "молча" in result["description"].lower()
    assert "сообщит собеседнику" in result["description"].lower()  # system announces, not the model
    assert result["parameters"]["type"] == "object"
    assert result["parameters"]["properties"] == {}


def test_schedule_callback_to_realtime_format():
    result = SCHEDULE_CALLBACK.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "schedule_callback"
    assert "обратный звонок" in result["description"].lower()
    assert "ISO 8601" in result["description"]
    assert result["parameters"]["type"] == "object"
    assert "datetime" in result["parameters"]["properties"]
    assert result["parameters"]["properties"]["datetime"]["type"] == "string"
    assert "notes" in result["parameters"]["properties"]
    assert result["parameters"]["required"] == ["datetime"]
    assert result["parameters"]["additionalProperties"] is False
