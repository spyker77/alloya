from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.manual import eval_voice
from tests.manual._conversation_spec import SCENARIOS, ConvResult


@pytest.mark.parametrize("reason", ["assistant_request", "client_end", None, "silence_timeout"])
def test_voice_dataset_grades_real_natural_ending(reason):
    scenario = next(case for case in SCENARIOS if case.name == "ends_call_on_goodbye")
    result = ConvResult(
        "",
        "Тверская, 12. До свидания!",
        [],
        audio_bytes=100,
        end_reason=reason,
        server_turns=[("user", "Какой адрес?"), ("assistant", "Тверская, 12."), ("user", "До свидания!")],
    )
    ctx = SimpleNamespace(output=result, metadata=scenario.expect)
    checks = {
        key: value
        for evaluator in eval_voice._build_dataset([scenario.name]).evaluators
        for key, value in evaluator.evaluate(ctx).items()
    }
    assert all(checks.values()) is (reason == "assistant_request")


async def test_voice_task_preserves_the_scenarios_no_hangup_policy(monkeypatch):
    scenario = next(case for case in SCENARIOS if case.name == "ends_call_on_goodbye")
    call = AsyncMock(return_value=ConvResult("", "", [], end_reason="assistant_request"))
    monkeypatch.setattr(eval_voice, "_setup_assistant", AsyncMock(return_value="assistant"))
    monkeypatch.setattr(eval_voice, "persona_conversation", call)
    await eval_voice._make_task("http://localhost", {"Authorization": "Bearer token"})(scenario)
    call.assert_awaited_once_with("token", "assistant", scenario.persona, False)
