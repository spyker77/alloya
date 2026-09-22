import importlib
import pkgutil
from uuid import uuid4

import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from tests.e2e.fake_classifier import build_app

import src.ai.agents
from src.ai.agents.control_agent import INSTRUCTIONS, ControlAction, ControlDecision, SideActionEnum
from src.ai.control import decide_action
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef

TECH = TeammateRef(assistant_id=uuid4(), name="Техподдержка", description="технические проблемы, ошибки, вход")
CALLER_TURN = [MessageInput(speaker=SpeakerEnum.CALLER, content="приложение выдаёт ошибку при входе, не могу зайти")]


def _model_against(app) -> OpenAIChatModel:
    client = AsyncOpenAI(
        api_key="test",
        base_url="http://fake/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)),
    )
    return OpenAIChatModel("gpt://folder/aliceai-llm-flash/latest", provider=OpenAIProvider(openai_client=client))


def _point_control_agent_at(
    monkeypatch,
    action: str,
    target_index: int,
    confidence: float,
    actions: list[str] | None = None,
    pending_actions: list[str] | None = None,
) -> None:
    app = build_app(action, target_index, confidence, actions or [], pending_actions or [])
    agent = Agent(_model_against(app), output_type=ControlDecision, instructions=INSTRUCTIONS, defer_model_check=True)
    monkeypatch.setattr("src.ai.control.control_agent", agent)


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


async def test_fake_classifier_forces_a_route(monkeypatch):
    _point_control_agent_at(monkeypatch, action="route", target_index=1, confidence=0.95)  # #1 in [TECH]

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.ROUTE  # the fake's tool-call ControlDecision decoded end-to-end
    assert out.target is not None and out.target.name == "Техподдержка"  # resolved from the roster by index


async def test_fake_classifier_stay_is_the_default(monkeypatch):
    _point_control_agent_at(monkeypatch, action="stay", target_index=0, confidence=0.95)

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.STAY
    assert out.target is None


async def test_route_below_floor_degrades_to_stay(monkeypatch):
    _point_control_agent_at(monkeypatch, action="route", target_index=1, confidence=0.4)  # < ROUTE floor 0.6

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.STAY  # real threshold guard fired on a real (fake) low-confidence response


async def test_route_to_out_of_range_index_degrades_to_stay(monkeypatch):
    _point_control_agent_at(monkeypatch, action="route", target_index=5, confidence=0.95)  # roster has 1 → out of range

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.STAY  # out-of-range index → safe fail-closed degrade


async def test_fake_classifier_decodes_a_confirmed_side_action(monkeypatch):
    _point_control_agent_at(monkeypatch, action="stay", target_index=0, confidence=0.95, actions=["schedule_callback"])

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.STAY
    assert out.actions == [SideActionEnum.SCHEDULE_CALLBACK]  # decoded end-to-end, ready for off-band dispatch


async def test_fake_classifier_keeps_a_pending_action_unfired(monkeypatch):
    _point_control_agent_at(
        monkeypatch,
        action="stay",
        target_index=0,
        confidence=0.95,
        pending_actions=["schedule_callback"],
    )

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.actions == []  # nothing to execute this turn


async def test_a_degraded_decision_drops_the_side_action_with_it(monkeypatch):
    _point_control_agent_at(monkeypatch, action="route", target_index=1, confidence=0.4, actions=["schedule_callback"])

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.action == ControlAction.STAY  # flow degraded
    assert out.actions == []  # ...and so did the callback


async def test_a_confident_decision_still_carries_its_side_action(monkeypatch):
    _point_control_agent_at(monkeypatch, action="route", target_index=1, confidence=0.9, actions=["schedule_callback"])

    out = await decide_action(CALLER_TURN, [TECH], "Координатор", "приём обращений", False, {})

    assert out.actions == [SideActionEnum.SCHEDULE_CALLBACK]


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
