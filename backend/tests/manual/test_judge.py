import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openrouter import OpenRouterProvider

from tests.manual import _judge


async def test_a_stalled_judge_expires_within_its_own_budget(monkeypatch):
    async def wait(prompt):
        await asyncio.Event().wait()

    monkeypatch.setattr(_judge, "JUDGE_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(_judge, "judge_agent", lambda *args: SimpleNamespace(run=AsyncMock(side_effect=wait)))
    async with asyncio.timeout(1) as outer:
        with pytest.raises(TimeoutError):
            await _judge.judge_rubric("Вопрос", "Ответ", "Критерий")
    assert not outer.expired()


@pytest.mark.parametrize(
    ("provider", "effort"),
    [("openai/flex", "medium"), ("openai/flex", None), (None, "medium"), (None, None)],
)
async def test_judge_sends_its_route_and_reasoning_without_changing_the_verdict(monkeypatch, provider, effort):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-judge",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-6-sol",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"passes": false, "why": "Выдумана скидка"}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    monkeypatch.setattr(_judge, "JUDGE_PROVIDER", provider)
    monkeypatch.setattr(_judge, "JUDGE_REASONING_EFFORT", effort)
    async with AsyncOpenAI(
        api_key="test",
        base_url="https://openrouter.invalid/api/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(
            _judge,
            "build_openrouter_model",
            lambda model: OpenAIChatModel(model, provider=OpenRouterProvider(openai_client=client)),
        )
        _judge.judge_agent.cache_clear()
        try:
            verdict = await _judge.judge_rubric("Сколько стоит?", "Тысяча рублей со скидкой", "Цена — тысяча рублей")
        finally:
            _judge.judge_agent.cache_clear()

    assert verdict.passes is False
    assert len(requests) == 1
    request = requests[0]
    assert request["model"] == _judge.JUDGE_MODEL
    assert request["response_format"]["type"] == "json_schema"
    assert request.get("provider") == ({"only": [provider], "allow_fallbacks": False} if provider else None)
    assert request.get("reasoning") == ({"effort": effort} if effort else None)
