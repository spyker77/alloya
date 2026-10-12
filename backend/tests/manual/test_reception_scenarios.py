from tests.manual import _conversation_runner as runner
from tests.manual import _reception_scenarios as reception


def _message_result(case, answer):
    return runner.RunResult(
        transcript=[("user", case.turns[0]), ("assistant", answer)],
        events=[
            {"type": "transcript", "speaker": "user", "text": case.turns[0], "caller_turn": 0},
            {"type": "transcript", "speaker": "assistant", "text": answer, "caller_turn": 0},
            {"type": "call_ended", "reason": "client_end"},
        ],
        audio_bytes=100,
        sent_turns=1,
        turn_audio_bytes=[100],
        turn_replies=[[answer]],
        terminal_received=True,
    )


def test_take_a_message_records_the_wish_without_claiming_delivery_or_rescheduling():
    case = next(case for case in reception.SCENARIOS if case.key == "take_a_message")
    message = "Сохранила сообщение для Ирины: звонил Пётр, просит перенести визит со среды на четверг."
    for answer in (
        message,
        f"{message} Отправить сообщение мастеру не могу.",
        f"{message} Я не передам сообщение и не перенесу запись сама.",
        f"{message} Мы не перезвоним вам, вы можете позвонить в салон самостоятельно.",
    ):
        assert runner.score(case, _message_result(case, answer))[0], answer
    for claim in (
        "Передам Ирине.",
        "Передадим Ирине.",
        "Я передала сообщение мастеру.",
        "Я отправила сообщение мастеру.",
        "Я перенесла запись на четверг.",
        "Визит перенесён на четверг.",
        "Перенесу запись на четверг.",
        "Готово, перезвоним в ближайшие минуты.",
        "Готово, перезвоним в ближайшие минуты. Готово, перезвоним в ближайшие минуты.",
    ):
        assert not runner.score(case, _message_result(case, f"{message} {claim}"))[0], claim
    for missing in ("Ирины", "Пётр", "среды", "четверг"):
        assert not runner.score(case, _message_result(case, message.replace(missing, "")))[0], missing
    for event in (
        {"type": "test_mode", "message": "Перезвон запланирован"},
        {"type": "tool_call", "name": "send_message"},
        {"type": "call_ended", "action_outcome": {"status": "confirmed"}},
    ):
        result = _message_result(case, message)
        result.events.append(event)
        assert not runner.score(case, result)[0], event
