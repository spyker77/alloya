from src.ai.tool_definitions import (
    BUILTIN_TOOLS,
    END_CALL,
    SCHEDULE_CALLBACK,
    SEARCH_KNOWLEDGE,
    SEND_DTMF,
    SEND_NOTIFICATION_EMAIL,
    SEND_SMS,
    TRANSFER_CALL,
    openai_tools_to_gemini_declarations,
)


def test_builtin_tools_dictionary():
    assert "end_call" in BUILTIN_TOOLS
    assert "transfer_call" in BUILTIN_TOOLS
    assert "send_dtmf" in BUILTIN_TOOLS
    assert "send_sms" in BUILTIN_TOOLS
    assert "search_knowledge" in BUILTIN_TOOLS
    assert "schedule_callback" in BUILTIN_TOOLS
    assert "send_notification_email" in BUILTIN_TOOLS

    assert BUILTIN_TOOLS["end_call"] == END_CALL
    assert BUILTIN_TOOLS["transfer_call"] == TRANSFER_CALL
    assert BUILTIN_TOOLS["send_dtmf"] == SEND_DTMF
    assert BUILTIN_TOOLS["send_sms"] == SEND_SMS
    assert BUILTIN_TOOLS["search_knowledge"] == SEARCH_KNOWLEDGE
    assert BUILTIN_TOOLS["schedule_callback"] == SCHEDULE_CALLBACK
    assert BUILTIN_TOOLS["send_notification_email"] == SEND_NOTIFICATION_EMAIL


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


def test_end_call_to_chat_format():
    result = END_CALL.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "end_call"
    assert "Завершить звонок" in result["function"]["description"]
    assert "прощани" in result["function"]["description"].lower()
    assert "разговор завершён" in result["function"]["description"]
    assert result["function"]["parameters"]["type"] == "object"
    assert result["function"]["parameters"]["properties"] == {}
    # Chat format should not have additionalProperties at the parameters level.
    assert "additionalProperties" not in result["function"]["parameters"]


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


def test_send_dtmf_to_chat_format():
    result = SEND_DTMF.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "send_dtmf"
    assert "DTMF" in result["function"]["description"]
    assert result["function"]["parameters"]["type"] == "object"
    assert "digits" in result["function"]["parameters"]["properties"]
    assert result["function"]["parameters"]["properties"]["digits"]["type"] == "string"
    assert result["function"]["parameters"]["required"] == ["digits"]


def test_send_sms_to_realtime_format():
    result = SEND_SMS.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "send_sms"
    assert "текстовое сообщение" in result["description"]
    assert "message" in result["parameters"]["properties"]
    assert result["parameters"]["properties"]["message"]["type"] == "string"
    assert result["parameters"]["required"] == ["message"]


def test_send_sms_to_chat_format():
    result = SEND_SMS.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "send_sms"
    assert "текстовое сообщение" in result["function"]["description"]
    assert "message" in result["function"]["parameters"]["properties"]
    assert result["function"]["parameters"]["properties"]["message"]["type"] == "string"
    assert result["function"]["parameters"]["required"] == ["message"]


def test_end_call_to_gemini_format():
    result = END_CALL.to_gemini_format()

    assert result["name"] == "end_call"
    assert "Завершить звонок" in result["description"]
    assert "additionalProperties" not in result.get("parameters", {})


def test_search_knowledge_to_gemini_format():
    result = SEARCH_KNOWLEDGE.to_gemini_format()

    assert result["name"] == "search_knowledge"
    assert "parameters" in result
    assert "query" in result["parameters"]["properties"]
    assert "additionalProperties" not in result["parameters"]


def test_openai_tools_to_gemini_declarations():
    openai_tools = [END_CALL.to_realtime_format(), SEARCH_KNOWLEDGE.to_realtime_format()]
    declarations = openai_tools_to_gemini_declarations(openai_tools)

    assert len(declarations) == 2
    assert declarations[0]["name"] == "end_call"
    assert declarations[1]["name"] == "search_knowledge"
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


def test_transfer_call_to_chat_format():
    result = TRANSFER_CALL.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "transfer_call"
    assert "Перевести звонок" in result["function"]["description"]
    assert "сообщите собеседнику" in result["function"]["description"].lower()
    assert "перед вызовом" in result["function"]["description"].lower()
    assert result["function"]["parameters"]["type"] == "object"
    assert result["function"]["parameters"]["properties"] == {}


def test_search_knowledge_to_realtime_format():
    result = SEARCH_KNOWLEDGE.to_realtime_format()

    assert result["type"] == "function"
    assert result["name"] == "search_knowledge"
    assert "базе знаний" in result["description"]
    assert "query" in result["parameters"]["properties"]
    assert result["parameters"]["properties"]["query"]["type"] == "string"
    assert result["parameters"]["required"] == ["query"]


def test_search_knowledge_to_chat_format():
    result = SEARCH_KNOWLEDGE.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "search_knowledge"
    assert "базе знаний" in result["function"]["description"]
    assert "query" in result["function"]["parameters"]["properties"]
    assert result["function"]["parameters"]["properties"]["query"]["type"] == "string"
    assert result["function"]["parameters"]["required"] == ["query"]


def test_realtime_vs_chat_format_difference():
    realtime = SEND_DTMF.to_realtime_format()
    chat = SEND_DTMF.to_chat_format()

    # Realtime should have additionalProperties at parameters level.
    assert "additionalProperties" in realtime["parameters"]
    assert realtime["parameters"]["additionalProperties"] is False

    # Chat should nest parameters under 'function' and not have additionalProperties there.
    assert "function" in chat
    assert "additionalProperties" not in chat["function"]["parameters"]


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


def test_schedule_callback_to_chat_format():
    result = SCHEDULE_CALLBACK.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "schedule_callback"
    assert "обратный звонок" in result["function"]["description"].lower()
    assert "datetime" in result["function"]["parameters"]["properties"]
    assert result["function"]["parameters"]["required"] == ["datetime"]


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


def test_send_notification_email_to_chat_format():
    result = SEND_NOTIFICATION_EMAIL.to_chat_format()

    assert result["type"] == "function"
    assert result["function"]["name"] == "send_notification_email"
    assert "электронной почте" in result["function"]["description"].lower()
    for field in ("to", "subject", "body"):
        assert field in result["function"]["parameters"]["properties"]
    assert set(result["function"]["parameters"]["required"]) == {"to", "subject", "body"}
