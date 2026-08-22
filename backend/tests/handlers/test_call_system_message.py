from types import SimpleNamespace

from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE, DTMF_CAPTURE_HINT
from src.enums.telephony import CallDirectionEnum
from src.handlers.call import call_system_message

BRIEFING = "Заказ №123 готов, доставка в пятницу — сообщить клиенту."


def _call(direction=CallDirectionEnum.OUTGOING, call_variables=None, parent_call_id=None):
    return SimpleNamespace(direction=direction, call_variables=call_variables, parent_call_id=parent_call_id)


def _config(system_prompt="Ты — администратор салона."):
    return SimpleNamespace(system_prompt=system_prompt)


def test_the_briefing_lands_in_the_system_message():
    message = call_system_message(_config(), _call(call_variables={CALL_CONTEXT_VARIABLE: BRIEFING}))

    assert "Цель этого звонка" in message
    assert BRIEFING in message


def test_no_briefing_means_no_context_section():
    assert "Цель этого звонка" not in call_system_message(_config(), _call())


def test_a_callback_with_a_briefing_keeps_both_blocks():
    call = _call(
        call_variables={CALL_CONTEXT_VARIABLE: BRIEFING, "callback_notes": "уточнить время визита"},
        parent_call_id="parent",
    )

    message = call_system_message(_config(), call)

    assert "ОБРАТНЫЙ звонок" in message
    assert "уточнить время визита" in message
    assert BRIEFING in message


def test_the_briefing_precedes_the_channel_hints():
    message = call_system_message(_config(), _call(call_variables={CALL_CONTEXT_VARIABLE: BRIEFING}))

    assert message.index(BRIEFING) < message.index(DTMF_CAPTURE_HINT.strip()[:30])
