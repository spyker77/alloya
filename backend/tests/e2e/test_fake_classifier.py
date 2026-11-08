import importlib
import os
import pkgutil
import subprocess
import sys
from pathlib import Path

import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

import src.ai.agents
from tests.e2e.fake_classifier import build_app


def test_fake_classifier_imports_without_provider_credentials():
    result = subprocess.run(
        [sys.executable, "-c", "import tests.e2e.fake_classifier"],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "YANDEX_API_KEY": "", "SELECTEL_API_KEY": "", "OPENAI_API_KEY": ""},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _model_against(app) -> OpenAIChatModel:
    client = AsyncOpenAI(
        api_key="test",
        base_url="http://fake/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)),
    )
    return OpenAIChatModel("gpt://folder/aliceai-llm-flash/latest", provider=OpenAIProvider(openai_client=client))


def _agents() -> dict[str, Agent]:
    found: dict[str, Agent] = {}
    for mod in pkgutil.iter_modules(src.ai.agents.__path__):
        module = importlib.import_module(f"src.ai.agents.{mod.name}")
        found.update({f"{mod.name}.{name}": obj for name, obj in vars(module).items() if isinstance(obj, Agent)})
    return found


@pytest.mark.parametrize("label", sorted(_agents()))
async def test_fake_classifier_satisfies_every_agent_schema(label):
    probe = Agent(_model_against(build_app()), output_type=_agents()[label].output_type, defer_model_check=True)

    assert (await probe.run("проверка")).output is not None


async def _decide(app, parameters: dict) -> dict:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://fake") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"tools": [{"function": {"name": "final_result", "parameters": parameters}}]},
        )
    call = response.json()["choices"][0]["message"]["tool_calls"][0]
    return orjson.loads(call["function"]["arguments"])


CONTROL_SCHEMA = {
    "properties": {
        "action": {"type": "string"},
        "target_index": {"type": "integer"},
        "confidence": {"type": "number"},
    }
}
OTHER_AGENT_SCHEMA = {"properties": {"summary": {"type": "string"}, "confidence": {"type": "number"}}}


async def test_target_sequence_is_consumed_in_order():
    app = build_app(action="route", target_sequence=[1, 0])

    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 1
    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 0


async def test_the_sequence_holds_its_last_value_when_exhausted():
    app = build_app(action="route", target_sequence=[1, 0])

    for _ in range(3):
        await _decide(app, CONTROL_SCHEMA)
    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 0


async def test_other_agents_do_not_advance_the_sequence():
    app = build_app(action="route", target_sequence=[1, 0])

    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 1
    await _decide(app, OTHER_AGENT_SCHEMA)
    await _decide(app, OTHER_AGENT_SCHEMA)
    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 0


async def test_without_a_sequence_the_static_index_is_used():
    app = build_app(action="route", target_index=2)

    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 2
    assert (await _decide(app, CONTROL_SCHEMA))["target_index"] == 2
