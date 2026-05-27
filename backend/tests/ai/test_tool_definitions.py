from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    SEND_DTMF,
    SEND_NOTIFICATION_EMAIL,
    SEND_SMS,
    TRANSFER_CALL,
    openai_tools_to_gemini_declarations,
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


def test_send_dtmf_to_realtime_format():
    result = SEND_DTMF.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "send_dtmf"
    assert "DTMF" in result["description"]
    assert result["parameters"]["type"] == "object"
    assert "digits" in result["parameters"]["properties"]
    assert result["parameters"]["properties"]["digits"]["type"] == "string"
    assert result["parameters"]["required"] == ["digits"]
    assert result["parameters"]["additionalProperties"] is False


def test_send_sms_to_realtime_format():
    result = SEND_SMS.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "send_sms"
    assert "текстовое сообщение" in result["description"]
    assert "message" in result["parameters"]["properties"]
    assert result["parameters"]["properties"]["message"]["type"] == "string"
    assert result["parameters"]["required"] == ["message"]


def test_end_call_to_gemini_format():
    result = END_CALL.to_gemini_format()

    assert result["name"] == "end_call"
    assert "Завершить звонок" in result["description"]
    assert "additionalProperties" not in result.get("parameters", {})


def test_openai_tools_to_gemini_declarations():
    openai_tools = [END_CALL.to_realtime_format(), TRANSFER_CALL.to_realtime_format()]
    declarations = openai_tools_to_gemini_declarations(openai_tools)

    assert len(declarations) == 2
    assert declarations[0]["name"] == "end_call"
    assert declarations[1]["name"] == "transfer_call"
    for decl in declarations:
        assert "type" not in decl  # Gemini doesn't use "type": "function"
        assert "additionalProperties" not in decl.get("parameters", {})


def test_openai_tools_to_gemini_declarations_empty():
    assert openai_tools_to_gemini_declarations([]) == []


def test_openai_tools_to_gemini_declarations_skips_non_function():
    tools = [{"type": "something_else", "name": "foo"}]
    assert openai_tools_to_gemini_declarations(tools) == []


def test_transfer_call_to_realtime_format():
    result = TRANSFER_CALL.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "transfer_call"
    assert "Перевести звонок" in result["description"]
    assert "сообщите собеседнику" in result["description"].lower()
    assert "перед вызовом" in result["description"].lower()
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


def test_send_notification_email_to_realtime_format():
    result = SEND_NOTIFICATION_EMAIL.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "send_notification_email"
    assert "электронной почте" in result["description"].lower()
    assert result["parameters"]["type"] == "object"
    for field in ("to", "subject", "body"):
        assert field in result["parameters"]["properties"]
        assert result["parameters"]["properties"][field]["type"] == "string"
    assert set(result["parameters"]["required"]) == {"to", "subject", "body"}
    assert result["parameters"]["additionalProperties"] is False
