from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.ai import control
from src.ai.agents.control_agent import ControlAction, ControlDecision, SideActionEnum
from src.ai.control import ControlOutcome, decide_action
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef


@pytest.mark.parametrize(
    ("action", "acted"),
    [
        (ControlAction.STAY, False),
        (ControlAction.ROUTE, True),
        (ControlAction.END, True),
        (ControlAction.ESCALATE, True),
    ],
)
def test_control_outcome_acted(action, acted):
    assert ControlOutcome(action=action, target=None, usage=None).acted is acted


SALES = TeammateRef(assistant_id=uuid4(), name="Эмма из продаж", description="покупка, цены, тарифы")
TECH = TeammateRef(assistant_id=uuid4(), name="Техподдержка", description="ошибки, настройка")
TEAM = [SALES, TECH]
CUR, CUR_DESC = "Координатор", "приём обращений и маршрутизация"


def _caller(text: str) -> MessageInput:
    return MessageInput(speaker=SpeakerEnum.CALLER, content=text)


def _mock_run(monkeypatch, action: ControlAction, target_index: int = 0, confidence: float = 0.9) -> None:
    result = SimpleNamespace(
        output=ControlDecision(action=action, target_index=target_index, confidence=confidence, reason="t"),
        usage=MagicMock(),
    )
    monkeypatch.setattr(control.control_agent, "run", AsyncMock(return_value=result))


async def test_route_resolves_by_index(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ROUTE, target_index=1)  # SALES is #1 in TEAM
    out = await decide_action([_caller("хочу купить, расскажите про тарифы")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.ROUTE and out.target is SALES
    assert out.usage is not None


async def test_route_resolves_second_teammate_by_index(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ROUTE, target_index=2)  # TECH is #2
    out = await decide_action([_caller("приложение не работает")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.ROUTE and out.target is TECH


async def test_stay_returns_no_target(monkeypatch):
    _mock_run(monkeypatch, ControlAction.STAY)
    out = await decide_action([_caller("какой у вас график работы?")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY and out.target is None


async def test_route_below_confidence_stays(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ROUTE, target_index=1, confidence=0.3)
    out = await decide_action([_caller("эээ, не уверен")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY  # guardrail: low confidence → stay


async def test_route_out_of_range_index_stays(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ROUTE, target_index=5)  # roster has 2 → fail-closed
    out = await decide_action([_caller("хочу счёт-фактуру")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY  # guardrail: hallucinated / no specialist → stay


async def test_route_index_zero_stays(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ROUTE, target_index=0)  # 0 = no target chosen
    out = await decide_action([_caller("эээ")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY


async def test_end_resolves(monkeypatch):
    _mock_run(monkeypatch, ControlAction.END, confidence=0.9)
    out = await decide_action([_caller("спасибо, всё, до свидания")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.END and out.target is None


async def test_end_below_terminal_confidence_stays(monkeypatch):
    _mock_run(monkeypatch, ControlAction.END, confidence=0.6)  # below TERMINAL_MIN_CONFIDENCE
    out = await decide_action([_caller("ну наверное всё")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY  # guardrail: don't hang up on a shaky goodbye


async def test_escalate_resolves(monkeypatch):
    _mock_run(monkeypatch, ControlAction.ESCALATE, confidence=0.9)
    out = await decide_action([_caller("соедините с живым человеком")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.ESCALATE and out.target is None


@pytest.mark.parametrize("action", [ControlAction.END, ControlAction.ESCALATE], ids=["end", "escalate"])
async def test_single_assistant_terminal_actions_pass_through_empty_roster(monkeypatch, action):
    _mock_run(monkeypatch, action, confidence=0.9)
    out = await decide_action(
        [_caller("спасибо, на этом всё, до свидания")],
        [],
        "Ассистент аллоя",
        "помощь по сервису",
    )
    assert out.action == action and out.target is None


async def test_no_caller_turn_skips_llm(monkeypatch):
    spy = AsyncMock()
    monkeypatch.setattr(control.control_agent, "run", spy)
    out = await decide_action(
        [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!")],
        TEAM,
        CUR,
        CUR_DESC,
    )
    assert out.action == ControlAction.STAY and out.usage is None
    spy.assert_not_called()


async def test_agent_error_stays(monkeypatch):
    monkeypatch.setattr(control.control_agent, "run", AsyncMock(side_effect=RuntimeError("boom")))
    out = await decide_action([_caller("хочу купить")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY and out.usage is None  # failure is safe → stay


async def test_agent_timeout_stays(monkeypatch):
    monkeypatch.setattr(control.control_agent, "run", AsyncMock(side_effect=TimeoutError()))
    out = await decide_action(
        [
            MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте, чем помочь?"),
            _caller("хочу купить, сколько стоит"),
        ],
        TEAM,
        CUR,
        CUR_DESC,
    )
    assert out.action == ControlAction.STAY and out.usage is None  # slow supervisor degrades safely to stay


async def test_prompt_carries_current_assistant_identity(monkeypatch):
    captured = {}

    async def _capture(prompt, *a, **k):
        captured["prompt"] = prompt
        return SimpleNamespace(
            output=ControlDecision(action=ControlAction.STAY, confidence=0.9, reason="t"),
            usage=MagicMock(),
        )

    monkeypatch.setattr(control.control_agent, "run", _capture)
    await decide_action([_caller("приложение выдаёт ошибку")], TEAM, "Техподдержка", "ошибки и настройка")
    assert "Текущий ассистент: Техподдержка" in captured["prompt"]


def _mock_actions(
    monkeypatch,
    action: ControlAction,
    actions: list,
    confidence: float = 0.9,
    pending: list | None = None,
) -> None:
    result = SimpleNamespace(
        output=ControlDecision(
            action=action,
            target_index=0,
            confidence=confidence,
            reason="t",
            actions=actions,
            pending_actions=pending or [],
        ),
        usage=MagicMock(),
    )
    monkeypatch.setattr(control.control_agent, "run", AsyncMock(return_value=result))


async def test_side_actions_ride_on_stay(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [SideActionEnum.SEND_EMAIL])
    out = await decide_action([_caller("пришлите на ivan@example.com прайс")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.STAY and out.actions == [SideActionEnum.SEND_EMAIL]  # orthogonal to flow


async def test_side_actions_ride_on_end(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.END, [SideActionEnum.SEND_EMAIL, SideActionEnum.SCHEDULE_CALLBACK])
    out = await decide_action([_caller("пришлите письмо и перезвоните завтра, до свидания")], TEAM, CUR, CUR_DESC)
    assert out.action == ControlAction.END
    assert set(out.actions) == {SideActionEnum.SEND_EMAIL, SideActionEnum.SCHEDULE_CALLBACK}


async def test_irreversible_email_gated_below_terminal_confidence(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [SideActionEnum.SEND_EMAIL], confidence=0.5)
    out = await decide_action([_caller("да, отправьте")], TEAM, CUR, CUR_DESC)
    assert SideActionEnum.SEND_EMAIL not in out.actions  # irreversible write suppressed on thin evidence


async def test_irreversible_email_commits_at_high_confidence(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [SideActionEnum.SEND_EMAIL], confidence=0.9)
    out = await decide_action([_caller("да, отправьте")], TEAM, CUR, CUR_DESC)
    assert SideActionEnum.SEND_EMAIL in out.actions  # clears the terminal (hangup-level) bar


async def test_reversible_callback_not_gated_by_confidence(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [SideActionEnum.SCHEDULE_CALLBACK], confidence=0.5)
    out = await decide_action([_caller("да, перезвоните")], TEAM, CUR, CUR_DESC)
    assert SideActionEnum.SCHEDULE_CALLBACK in out.actions  # reversible action rides the settle-gate at any confidence


async def test_side_actions_default_empty(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [])
    out = await decide_action([_caller("а во сколько вы открываетесь?")], TEAM, CUR, CUR_DESC)
    assert out.actions == []


async def test_pending_action_is_not_committed(monkeypatch):
    _mock_actions(monkeypatch, ControlAction.STAY, [], pending=[SideActionEnum.SEND_EMAIL])
    out = await decide_action([_caller("пришлите на ivan@example.com")], TEAM, CUR, CUR_DESC)
    assert out.actions == []
