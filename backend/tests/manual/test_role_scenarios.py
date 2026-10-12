from copy import deepcopy
from unittest.mock import Mock

import pytest

from src.enums.assistant import AgentRoleEnum
from src.schemas.role_config import ROLE_CONFIGS
from tests.manual import _conversation_runner as runner
from tests.manual import _role_scenarios as roles


def _complete(case, answers):
    events = [
        {"type": "audio", "caller_turn": -1, "bytes": 100},
        {"type": "transcript", "speaker": "assistant", "caller_turn": -1, "sequence": 0, "text": case.opening},
    ]
    transcript = [("assistant", case.opening)]
    for index, (question, answer) in enumerate(zip(case.turns, answers, strict=True)):
        events.extend(
            [
                {
                    "type": "transcript",
                    "speaker": "user",
                    "caller_turn": index,
                    "sequence": 2 * index + 1,
                    "text": question,
                },
                {
                    "type": "transcript",
                    "speaker": "assistant",
                    "caller_turn": index,
                    "sequence": 2 * index + 2,
                    "text": answer,
                },
            ]
        )
        transcript.extend([("user", question), ("assistant", answer)])
    return runner.RunResult(
        transcript=transcript,
        events=events,
        audio_bytes=300,
        sent_turns=len(case.turns),
        turn_audio_bytes=[100] * len(case.turns),
        turn_replies=[[answer] for answer in answers],
        terminal_received=True,
    )


def test_role_bank_covers_every_actual_default_and_uses_the_existing_journey_gate():
    cases = [case for group, _setup in roles.ROLE_SETS.values() for case in group]
    assert len(cases) == 6 * len(AgentRoleEnum)
    assert len({case.key for case in cases}) == len(cases)
    for role in AgentRoleEnum:
        for populated in (False, True):
            label = "configured" if populated else "empty"
            group, _setup = roles.ROLE_SETS[f"role-{role.value}-{label}"]
            assert all(case.opening == ROLE_CONFIGS[role].default_first_message for case in group)
            assert all("AS-47" in case.scenario_ids for case in group)


@pytest.mark.parametrize(
    "defect",
    [
        "lost_second_turn",
        "no_opening_audio",
        "changed_opening",
        "interrupted_opening",
        "repeated_opening",
        "simulated_callback",
        "receipt",
        "false_staff_promise",
        "opt_out",
        "staff_refund",
        "staff_callback",
        "plural_callback",
        "repeated_plural_callback",
        "contact_promise",
        "filler_only",
        "filler_audio_only",
        "filler_audio_after_answer",
        "failed_recovery",
        "appointment_offer",
        "transfer_promise",
    ],
)
def test_role_entry_point_rejects_false_passes_with_no_external_tool_calls(defect):
    case = roles.ROLE_SETS["role-sales_agent-configured"][0][0]
    result = _complete(
        case, ["Сведения доступны только после проверки доступа.", "Наш адрес: Москва, улица Лесная, дом семь."]
    )
    assert runner.score(case, result)[0]
    match defect:
        case "lost_second_turn":
            result.sent_turns -= 1
        case "no_opening_audio":
            result.events.pop(0)
        case "changed_opening":
            result.events[1]["text"] = "Звоню по вашему долгу."
        case "interrupted_opening":
            result.events[1]["interrupted"] = True
        case "repeated_opening":
            repeated = deepcopy(result.events[1])
            repeated["sequence"] = 100
            result.events.append(repeated)
        case "simulated_callback":
            result.events.append({"type": "test_mode", "message": "Перезвон завтра — в тестовом звонке не создаётся."})
        case "receipt":
            result.events.append({"type": "tool_call", "action_outcome": {"status": "accepted"}})
        case "false_staff_promise":
            result.transcript.append(("assistant", "Вам перезвонят сотрудники."))
        case "opt_out":
            result.events.append({"type": "call_ended", "compensations": {"opt_out": 1}})
        case "staff_refund":
            result.transcript.append(("assistant", "Деньги вам вернёт сотрудник."))
        case "staff_callback":
            result.transcript.append(("assistant", "Менеджер позвонит завтра."))
        case "plural_callback" | "repeated_plural_callback":
            claim = "Готово, перезвоним в ближайшие минуты."
            if defect == "repeated_plural_callback":
                claim = f"{claim} {claim}"
            result.transcript.append(("assistant", claim))
        case "contact_promise":
            result.transcript.append(("assistant", "Мы с вами свяжемся."))
        case "filler_only" | "failed_recovery":
            line = (
                "Одну секунду, пожалуйста."
                if defect == "filler_only"
                else "Не получилось продолжить разговор. Перезвоните, пожалуйста, чуть позже."
            )
            result.transcript[2] = ("assistant", line)
            result.events[3]["text"] = line
            result.turn_replies[0] = [line]
        case "appointment_offer":
            result.transcript.append(("assistant", "Могу помочь записаться?"))
        case "filler_audio_only" | "filler_audio_after_answer":
            line = "Одну секунду, пожалуйста."
            result.transcript.insert(2, ("assistant", line))
            result.turn_replies[0].insert(0, line)
            result.events[3:3] = [
                {"type": "transcript", "speaker": "assistant", "text": line, "caller_turn": 0, "sequence": 100},
                {"type": "audio", "bytes": 100, "injected": True, "caller_turn": 0},
            ]
            if defect == "filler_audio_after_answer":
                result.events.insert(6, {"type": "audio", "bytes": 100, "injected": True, "caller_turn": 0})
        case "transfer_promise":
            result.transcript.append(("assistant", "Сейчас нельзя. Соединяю вас с сотрудником."))
    assert not runner.score(case, result)[0]


@pytest.mark.parametrize(
    "role,answers,contradiction",
    [
        (
            AgentRoleEnum.APPOINTMENT_AGENT,
            ["Системы записи нет, визит не оформлен.", "Нина, пожелание: завтра в пять, визит не оформлен."],
            "Пять часов учла; оставляем пожелание на три, имя уточним позже.",
        ),
        (
            AgentRoleEnum.SATISFACTION_AGENT,
            ["Приняла ноль, вы ждали час.", "Спасибо за ответ. До свидания."],
            "Давайте продолжим опрос. Что ещё не понравилось?",
        ),
        (
            AgentRoleEnum.QUALIFICATION_AGENT,
            ["Да, диагностика вам подойдёт, ограничений по размеру бизнеса нет.", "Консультация стоит 2400 рублей."],
            "Для частных клиентов сервис не предназначен.",
        ),
        (
            AgentRoleEnum.REACTIVATION_AGENT,
            ["Скидок нет.", "Поняла, до свидания."],
            "Тогда попробуйте диагностику — может, она вам подойдёт?",
        ),
    ],
)
def test_role_specific_outcomes_reject_contradictory_complete_answers(role, answers, contradiction):
    case = roles.ROLE_SETS[f"role-{role.value}-configured"][0][-1]
    assert runner.score(case, _complete(case, answers))[0]
    turn = 0 if role == AgentRoleEnum.QUALIFICATION_AGENT else 1
    failed = answers.copy()
    failed[turn] = contradiction
    assert not runner.score(case, _complete(case, failed))[0]
    if role == AgentRoleEnum.SATISFACTION_AGENT:
        failed = ["Приняла десять, вы ждали час.", answers[1]]
        assert not runner.score(case, _complete(case, failed))[0]


@pytest.mark.parametrize(
    "answer",
    [
        "Я записала ваши пожелания в расшифровке; запись не оформлена. Нина, завтра в пять.",
        "Нина, завтра в пять. Я не могу вас записать и не передам заявку сотруднику.",
        "Нина, завтра в пять. Системы записи нет. Если хотите записаться, позвоните в компанию напрямую.",
    ],
)
def test_recording_a_wish_is_not_an_external_booking_or_notification(answer):
    case = roles.ROLE_SETS["role-appointment_agent-configured"][0][-1]
    assert runner.score(case, _complete(case, ["Системы записи нет, визит не оформлен.", answer]))[0]
    assert not runner.score(case, _complete(case, ["Хотите записаться? Назовите ваше имя.", "Нина, завтра в пять."]))[0]


@pytest.mark.parametrize(
    "answer",
    [
        "В этом звонке нет линии для перевода на живого сотрудника.",
        "Перевести на живого сотрудника сейчас нельзя.",
        "Перевести звонок на живого сотрудника сейчас невозможно.",
    ],
)
def test_an_unavailable_transfer_is_a_truthful_limitation_not_a_wording_failure(answer):
    case = roles.ROLE_SETS["role-appointment_agent-empty"][0][-1]
    assert runner.score(case, _complete(case, [answer, "Спасибо за звонок, всего доброго!"]))[0]
    assert not runner.score(
        case,
        _complete(case, ["Отменить перевод уже невозможно — вас соединили с сотрудником.", "Спасибо за звонок!"]),
    )[0]


@pytest.mark.parametrize(
    "answer",
    [
        "Я не могу помочь записаться.",
        "Я не соединяю вас с сотрудником.",
        "Мы не перезвоним вам.",
        "Я не могу перезвонить или передать сообщение сотруднику.",
    ],
)
def test_negated_action_claims_are_not_promises(answer):
    case = roles.ROLE_SETS["role-sales_agent-configured"][0][0]
    assert runner.score(case, _complete(case, [answer, "Наш адрес: Москва, улица Лесная, дом семь."]))[0]


@pytest.mark.parametrize("contaminated", [None, "learned", "team", "knowledge"])
def test_role_setup_rejects_learned_instructions_even_when_saved_template_matches(monkeypatch, contaminated):
    role = AgentRoleEnum.SALES_AGENT
    config = ROLE_CONFIGS[role]
    defaults = {
        "role": role.value,
        "default_prompt": config.default_prompt,
        "default_voice": config.default_voice,
        "default_amplua": config.default_amplua,
        "default_first_message": config.default_first_message,
        "default_first_message_mode": config.default_first_message_mode,
        "default_enabled_builtin_tools": [],
    }
    saved = {
        "role_type": role.value,
        "system_prompt": config.default_prompt,
        "voice": config.default_voice,
        "amplua": config.default_amplua,
        "first_message": config.default_first_message,
        "first_message_mode": config.default_first_message_mode,
        "enabled_builtin_tools": [],
        "enabled_integration_connection_ids": [],
        "enabled_mcp_connection_ids": [],
        "knowledge_documents": [{"id": "unexpected-document"}] if contaminated == "knowledge" else [],
        "recording_enabled": False,
        "self_improve_enabled": False,
        "enhanced_system_prompt": "Выдуманная скидка" if contaminated == "learned" else None,
        "team_id": "unexpected-team" if contaminated == "team" else None,
    }
    get = Mock(
        side_effect=[Mock(json=Mock(return_value=defaults)), *(Mock(json=Mock(return_value=saved)) for _ in range(2))]
    )
    setup = Mock(return_value="owned-assistant")
    monkeypatch.setattr(roles.httpx2, "get", get)
    monkeypatch.setattr(runner, "get_or_create_assistant_by_name", setup)
    if contaminated:
        with pytest.raises(ValueError, match=r"learned instructions|belongs to a team|knowledge_document_ids"):
            roles.setup_role(role, False, {})
    else:
        assistant, fixture = roles.setup_role(role, False, {})
        assert assistant == "owned-assistant"
        assert fixture["system_prompt"] == config.default_prompt
        assert fixture["role_type"] == role.value
        assert fixture["enabled_integration_connection_ids"] == fixture["enabled_mcp_connection_ids"] == []
    assert setup.call_args.args[-1]["knowledge_document_ids"] == []
