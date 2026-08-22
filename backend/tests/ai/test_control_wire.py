from uuid import uuid4

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.ai.agents.control_agent import ControlAction, control_agent
from src.ai.control import ROUTE_MIN_CONFIDENCE, decide_action
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef

SALES = TeammateRef(assistant_id=uuid4(), name="Эмма из продаж", description="покупка, цены, тарифы")
TECH = TeammateRef(assistant_id=uuid4(), name="Техподдержка", description="ошибки, настройка")
TEAM = [SALES, TECH]
CUR, CUR_DESC = "Координатор", "приём обращений и маршрутизация"


def _caller(text: str) -> MessageInput:
    return MessageInput(speaker=SpeakerEnum.CALLER, content=text)


def _wire(args: dict) -> FunctionModel:
    def reply(messages, info):
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)])

    return FunctionModel(reply)


async def test_the_default_test_wire_reaches_decide_action_at_all():
    out = await decide_action([_caller("расскажите про тарифы")], TEAM, CUR, CUR_DESC, False)

    assert out.action == ControlAction.STAY
    assert out.usage is not None  # a real agent run produced real usage, not a mock


async def test_route_through_the_real_parser_resolves_the_roster_index():
    with control_agent.override(model=_wire({"action": "route", "target_index": 2, "confidence": 0.9, "reason": "t"})):
        out = await decide_action([_caller("приложение не работает")], TEAM, CUR, CUR_DESC, False)

    assert out.action == ControlAction.ROUTE
    assert out.target is TECH


async def test_a_hallucinated_roster_number_degrades_to_stay():
    with control_agent.override(model=_wire({"action": "route", "target_index": 7, "confidence": 0.9, "reason": "t"})):
        out = await decide_action([_caller("соедините с седьмым отделом")], TEAM, CUR, CUR_DESC, False)

    assert out.action == ControlAction.STAY


async def test_an_unconfident_route_degrades_to_stay():
    with control_agent.override(
        model=_wire(
            {
                "action": "route",
                "target_index": 1,
                "confidence": ROUTE_MIN_CONFIDENCE - 0.1,
                "reason": "t",
            }
        )
    ):
        out = await decide_action([_caller("может быть продажи, не уверен")], TEAM, CUR, CUR_DESC, False)

    assert out.action == ControlAction.STAY


async def test_garbage_on_the_wire_degrades_to_stay_not_a_crash():
    with control_agent.override(model=_wire({"action": "explode", "target_index": "not-a-number", "confidence": 5.0})):
        out = await decide_action([_caller("алло")], TEAM, CUR, CUR_DESC, False)

    assert out.action == ControlAction.STAY
    assert out.usage is None  # the degraded path carries no billable usage
