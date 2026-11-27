import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.agents.call_end_agent import call_end_agent
from src.ai.models import MODEL_REGISTRY, Unit, price_usage
from src.config import CONFIG
from src.enums.assistant import ModelProviderEnum
from src.infrastructure import generation, yandex


@pytest.mark.parametrize(
    ("primary", "backup", "credentials"),
    [
        ("deepseek-v4.1-flash-1017", "deepseek-v4.1-flash", ("YANDEX_API_KEY", "YANDEX_FOLDER_ID")),
        ("deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", ("SELECTEL_API_KEY",)),
    ],
)
def test_only_the_primary_can_use_its_configured_backup(monkeypatch, primary, backup, credentials):
    monkeypatch.setattr(generation, "TEXT_MODEL_ORDER", (primary, backup))
    for name in ("SELECTEL_API_KEY", "YANDEX_API_KEY", "YANDEX_FOLDER_ID"):
        monkeypatch.setattr(CONFIG, name, "test" if name in credentials else "")
    assert generation.generation_fallback(primary) == backup
    assert generation.generation_fallback(backup) is None
    assert generation.generation_fallback("aliceai-llm-flash") is None
    for name in credentials:
        with monkeypatch.context() as missing:
            missing.setattr(CONFIG, name, "")
            assert generation.generation_fallback(primary) is None


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"])
@pytest.mark.parametrize("limited", [False, True], ids=["typed-result", "quota-is-not-fallback"])
async def test_generation_configuration_preserves_typed_calls_usage_and_no_hidden_retry(monkeypatch, model, limited):
    monkeypatch.delattr(call_end_agent, "run")
    requests = []
    expected = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}" if model == "deepseek-v4.1-flash" else model

    def respond(request):
        assert request.url.host == ("yandex.invalid" if model == "deepseek-v4.1-flash" else "selectel.invalid")
        body = orjson.loads(request.content)
        requests.append(body)
        assert body["model"] == expected
        assert body["reasoning_effort"] == "none"
        assert body["temperature"] == 0
        schema = body["tools"][0]["function"]["parameters"]
        assert set(schema["properties"]["last_caller_move"]["enum"]) == {
            "continue",
            "ask",
            "close",
            "close_after_answer",
        }
        assert schema["properties"]["question_pending"]["type"] == "boolean"
        if limited:
            return httpx2.Response(429, json={"error": {"message": "quota", "type": "insufficient_quota"}})
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-native-model-contract",
                "object": "chat.completion",
                "created": 0,
                "model": expected,
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 10,
                    "total_tokens": 110,
                    "prompt_tokens_details": {"cached_tokens": 50},
                },
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_ending_1",
                                    "type": "function",
                                    "function": {
                                        "name": body["tools"][0]["function"]["name"],
                                        "arguments": '{"question_pending":true,"last_caller_move":"close_after_answer"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    def client_for(host):
        return AsyncOpenAI(
            api_key="test-key",
            base_url=f"https://{host}/v1",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        )

    async with client_for("yandex.invalid") as yandex_client, client_for("selectel.invalid") as selectel_client:
        monkeypatch.setattr(generation, "get_selectel_client", lambda: selectel_client)
        monkeypatch.setattr(generation, "get_yandex_vector_store_client", lambda: yandex_client)
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=yandex_client))
        assert generation.get_generation_client(model) is (
            yandex_client if model == "deepseek-v4.1-flash" else selectel_client
        )
        with call_end_agent.override(model=generation.build_agent_model(model)):
            if limited:
                with pytest.raises(ModelHTTPError):
                    await call_end_agent.run("Собеседник: Сколько стоит? Ответьте и на этом всё, до свидания")
            else:
                result = await call_end_agent.run("Собеседник: Сколько стоит? Ответьте и на этом всё, до свидания")
                assert result.output.question_pending and result.output.caller_closes and not result.output.finished
                usage = result.usage
                assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (100, 50, 10)
                units = {Unit.INPUT_TEXT_TOKEN: 50, Unit.CACHED_INPUT_TEXT_TOKEN: 50, Unit.OUTPUT_TEXT_TOKEN: 10}
                spec = MODEL_REGISTRY[model]
                assert spec.provider is (
                    ModelProviderEnum.YANDEX if model == "deepseek-v4.1-flash" else ModelProviderEnum.SELECTEL
                )
                assert price_usage(model, units) == sum(units[unit] * spec.rates[unit] for unit in units)
        assert len(requests) == 1
