import pytest

from tests.manual import probe_realtime_caller as probe
from tests.manual._conversation_spec import SCENARIOS, ConvResult


@pytest.mark.parametrize("reason", ["assistant_request", "client_end", None, "silence_timeout"])
def test_realtime_behavior_grades_the_terminal_not_a_synthetic_tool(reason):
    ending = next(case for case in SCENARIOS if case.name == "ends_call_on_goodbye")
    ordinary = next(case for case in SCENARIOS if case.name == "price_quote")
    result = ConvResult(
        "",
        "Тверская, 12. До свидания!",
        [],
        audio_bytes=100,
        end_reason=reason,
        server_turns=[("user", "Какой адрес?"), ("assistant", "Тверская, 12."), ("user", "До свидания!")],
    )
    assert probe._deterministic_ok(result, ending.expect) is (reason == "assistant_request")
    assert probe._deterministic_ok(result, ordinary.expect) is (reason in ("assistant_request", "client_end"))
    result.error = "bridge failed"
    assert not probe._deterministic_ok(result, ending.expect)
