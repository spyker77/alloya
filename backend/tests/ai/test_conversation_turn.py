from itertools import product

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.conversation_turn import (
    CONVERSATION_BASIS_MAX_CHARACTERS,
    ConversationDecision,
    ConversationFunctionEnum,
    ConversationTurn,
    SentenceProjectionError,
    conversation_decision_schema,
    conversation_function_turn,
    conversation_functions,
    conversation_sentence_schema,
    conversation_turn_schema,
    sentence_turn_arguments,
)
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallerIntentEnum,
    ControlAction,
    ConversationSpeechEnum,
    SideActionEnum,
)

CALLBACK = ExtractedCallback(
    request_turn=0,
    request_state=CallbackRequestEnum.ACTIVE,
    destination=CallbackDestinationEnum.CURRENT_LINE,
    datetime_iso="2099-01-02T15:00:00",
).model_dump(mode="json")


def _turn(**changes):
    return {
        "action": "stay",
        "actions": [],
        "intent": "question",
        "speech": "3200 рублей",
        **changes,
    }


def test_turns_admit_only_speech_or_control_or_waiting():
    invalid = [
        {"speech": ""},
        {"speech": "\u200b\u200d…"},
        *(
            {"speech": f"Цена 3200 рублей. {marker}Скрытый текст"}
            for marker in ("<think>", "</think>", "<｜", "<ds_safety>")
        ),
        {"action": "route", "target_index": 1},
        {"action": "route", "speech": ""},
        {"target_index": 1},
        {"actions": ["schedule_callback"], "intent": "other"},
        {"actions": ["opt_out", "schedule_callback"], "speech": ""},
        {"actions": ["opt_out", "opt_out"], "speech": ""},
        {"action": "end", "speech": ""},
        {"intent": "hold"},
        {"intent": "aside", "actions": ["schedule_callback"], "speech": ""},
        {"action": "unknown"},
        {"target_index": -1},
        {"other": True},
    ]
    for case in invalid:
        with pytest.raises(ValidationError):
            ConversationTurn.model_validate(_turn(**case))
    assert ConversationTurn.model_validate(_turn()).speech == "3200 рублей"
    assert ConversationTurn.model_validate(_turn(speech="x < 10")).speech == "x < 10"
    for action in SideActionEnum:
        turn = ConversationTurn.model_validate(_turn(actions=[action], speech=""))
        assert turn.actions == [action] and turn.intent is CallerIntentEnum.QUESTION
    for intent in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE):
        turn = ConversationTurn.model_validate(_turn(intent=intent, speech=""))
        assert not turn.speech and not turn.actions and turn.action is ControlAction.STAY


def test_answer_generation_cannot_override_the_team_selector():
    with pytest.raises(ValidationError):
        ConversationTurn.model_validate(_turn(action="route", speech=""))
    outcome = ConversationTurn.model_validate(_turn()).outcome()
    assert outcome.target is None and outcome.action is ControlAction.STAY
    assert "target_index" not in conversation_turn_schema(ConversationSpeechEnum.REQUIRED)["properties"]


def test_a_final_question_has_a_valid_answer_before_ending_without_side_actions():
    for permission in ConversationSpeechEnum:
        value = _turn(action="end", speech="По воскресеньям клиника закрыта.")
        turn = ConversationTurn.model_validate(value, context={"speech_permission": permission})
        assert turn.outcome().answer_pending
        assert turn.action is ControlAction.END
        assert turn.speech == value["speech"]
        assert Draft202012Validator(conversation_turn_schema(permission)).is_valid(value)
        for change in ({"speech": ""}, {"actions": ["schedule_callback"]}):
            with pytest.raises(ValidationError):
                ConversationTurn.model_validate(value | change, context={"speech_permission": permission})
            assert not Draft202012Validator(conversation_turn_schema(permission)).is_valid(value | change)
        closing = value | {"intent": "other"}
        if permission is ConversationSpeechEnum.ANSWER_ONLY:
            with pytest.raises(ValidationError):
                ConversationTurn.model_validate(closing, context={"speech_permission": permission})
            assert not Draft202012Validator(conversation_turn_schema(permission)).is_valid(closing)
        else:
            assert (
                ConversationTurn.model_validate(closing, context={"speech_permission": permission}).speech
                == value["speech"]
            )
            assert Draft202012Validator(conversation_turn_schema(permission)).is_valid(closing)


def test_the_wire_schema_expresses_the_same_silent_control_boundary():
    validator = Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.REQUIRED))
    for control in (
        {"action": "route", "target_index": 1},
        {"action": "end", "intent": "other", "actions": ["cancel_callback"]},
        {"actions": ["schedule_callback"], "intent": "other"},
        {"intent": "hold"},
        {"intent": "aside"},
    ):
        assert not validator.is_valid(_turn(**control))
    assert validator.is_valid(_turn())
    assert validator.is_valid(_turn(actions=["schedule_callback"], speech=""))


def test_the_wire_schema_rejects_empty_answers_and_conflicting_controls():
    validator = Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.REQUIRED))
    for invalid in (
        _turn(speech=""),
        _turn(intent="other", speech=""),
        _turn(action="end", speech=""),
        _turn(actions=["opt_out", "schedule_callback"], speech=""),
        _turn(actions=["opt_out", "opt_out"], speech=""),
    ):
        assert not validator.is_valid(invalid), invalid


def test_wire_and_runtime_agree_on_bounded_conversation_states():
    for permission in ConversationSpeechEnum:
        schema = conversation_turn_schema(permission)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        decision_schema = conversation_decision_schema(permission)
        Draft202012Validator.check_schema(decision_schema)
        assert next(iter(decision_schema["properties"])) == "basis"
        assert decision_schema["required"][0] == "basis"
        assert "basis" not in schema["properties"]
        decision_validator = Draft202012Validator(decision_schema)
        sentence_schema = conversation_sentence_schema(permission)
        Draft202012Validator.check_schema(sentence_schema)
        sentence_validator = Draft202012Validator(sentence_schema)
        assert list(sentence_schema["properties"]) == ["intent", "actions", "action", "sentences", "callback", "basis"]
        for action, actions, intent, speech in product(
            (ControlAction.STAY, ControlAction.END, ControlAction.ESCALATE),
            ([], *([action] for action in SideActionEnum), list(SideActionEnum), [SideActionEnum.OPT_OUT] * 2),
            CallerIntentEnum,
            ("", "Ответ"),
        ):
            value = _turn(action=action, actions=actions, intent=intent, speech=speech)
            try:
                ConversationTurn.model_validate(value, context={"speech_permission": permission})
                valid = True
            except ValidationError:
                valid = False
            assert validator.is_valid(value) is valid, (permission, value)
            decision = {
                "basis": "Условия компании учтены",
                "callback": CALLBACK
                if any(
                    action in (SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK) for action in actions
                )
                else None,
                **value,
            }
            callback_only = (
                intent is CallerIntentEnum.OTHER
                and action in (ControlAction.STAY, ControlAction.END)
                and actions in ([SideActionEnum.SCHEDULE_CALLBACK], [SideActionEnum.CANCEL_CALLBACK])
            )
            sentence_decision = {
                **{key: value for key, value in decision.items() if key != "speech"},
                "sentences": [speech] if speech else [],
            }
            assert sentence_validator.is_valid(sentence_decision) is decision_validator.is_valid(decision), (
                permission,
                sentence_decision,
            )
            try:
                proposed = ConversationDecision.model_validate(decision, context={"speech_permission": permission})
                decision_valid = True
                canonical = proposed.model_dump(exclude={"basis", "callback"})
                assert canonical["speech"] == ("" if callback_only else speech)
                ConversationTurn.model_validate(canonical, context={"speech_permission": permission})
            except ValidationError:
                decision_valid = False
            assert decision_valid is (valid or callback_only)
            assert decision_validator.is_valid(decision) is decision_valid, (permission, decision)


def test_callback_proposals_cannot_discard_invalid_speech_or_invalid_metadata():
    value = {
        "basis": "Отказ от перезвона",
        "callback": CALLBACK,
        **_turn(action="end", actions=["cancel_callback"], intent="other"),
    }
    for speech in (
        None,
        {},
        1,
        "я" * 4001,
        "<think>Скрытый текст",
        "```json\n{}\n```",
        "<tool_result>Готово</tool_result>",
    ):
        with pytest.raises(ValidationError):
            ConversationDecision.model_validate(value | {"speech": speech})
    for change in ({"basis": ""}, {"actions": ["unknown"]}, {"intent": "unknown"}, {"action": "unknown"}):
        with pytest.raises(ValidationError):
            ConversationDecision.model_validate(value | change)


def test_native_basis_is_bounded_metadata_not_a_domain_turn_field():
    validator = Draft202012Validator(conversation_decision_schema(ConversationSpeechEnum.REQUIRED))
    for addition in (
        {},
        *({"basis": value} for value in (None, "", 12, True, [], "я" * (CONVERSATION_BASIS_MAX_CHARACTERS + 1))),
    ):
        value = {**_turn(), "callback": None, **addition}
        assert not validator.is_valid(value)
        with pytest.raises(ValidationError):
            ConversationDecision.model_validate(value)
    value = {"basis": "я" * CONVERSATION_BASIS_MAX_CHARACTERS, "callback": None, **_turn()}
    assert validator.is_valid(value)
    assert ConversationDecision.model_validate(value).speech == value["speech"]
    with pytest.raises(ValidationError):
        ConversationTurn.model_validate(value)


def test_calculated_reply_keeps_the_basis_private_and_has_no_callback_authority():
    schema = conversation_sentence_schema(ConversationSpeechEnum.REQUIRED)
    functions = {
        tool["function"]["name"]: tool["function"]["parameters"] for tool in conversation_functions(schema, [], False)
    }
    ordinary = functions["conversation_turn"]["properties"]
    calculated = functions["calculate_answer"]["properties"]
    assert calculated == ordinary
    assert list(ordinary)[-2:] == ["sentences", "basis"]
    assert list(calculated)[-2:] == ["basis", "sentences"]

    value = {
        "intent": "question",
        "actions": [],
        "action": "stay",
        "basis": "4 × 940 = 3760; пакет 3440",
        "sentences": ["Пакетом — 3440 рублей."],
    }
    operation = ConversationFunctionEnum.CALCULATE
    projected = conversation_function_turn(operation, value, True)
    decision = ConversationDecision.model_validate({**sentence_turn_arguments(projected), "basis": projected["basis"]})
    assert decision.speech == value["sentences"][0]
    assert decision.callback is None and decision.actions == []
    for extra in ({"caller_turn": 1}, {"callback": CALLBACK}, {"actions": ["schedule_callback"]}):
        with pytest.raises(SentenceProjectionError):
            conversation_function_turn(operation, value | extra, True)


def test_callback_wire_requires_terms_while_runtime_retains_unusable_proposals_for_the_owner():
    validator = Draft202012Validator(conversation_decision_schema(ConversationSpeechEnum.REQUIRED))
    sentence_validator = Draft202012Validator(conversation_sentence_schema(ConversationSpeechEnum.REQUIRED))
    for actions in ([], ["schedule_callback"], ["cancel_callback"]):
        for metadata in ({}, {"callback": None}, {"callback": CALLBACK}, {"callback": {"request_state": "active"}}):
            value = {"basis": "Условия компании учтены", **_turn(actions=actions), **metadata}
            wire_valid = metadata == {"callback": CALLBACK} if actions else metadata in ({}, {"callback": None})
            assert validator.is_valid(value) is wire_valid, value
            sentence_value = {name: field for name, field in value.items() if name != "speech"}
            sentence_value["sentences"] = [value["speech"]]
            assert sentence_validator.is_valid(sentence_value) is wire_valid, sentence_value
            if actions or metadata in ({}, {"callback": None}):
                decision = ConversationDecision.model_validate(value)
                assert decision.actions == actions
                assert decision.speech == value["speech"]
                assert (decision.callback is not None) is (metadata == {"callback": CALLBACK})
            else:
                with pytest.raises(ValidationError):
                    ConversationDecision.model_validate(value)

    terms = {name: value for name, value in CALLBACK.items() if name not in ("request_turn", "request_state")}
    metadata = [{}, {"all_terms_accepted": True, "request_state": "confirmed"}]
    metadata += [{"all_terms_accepted": value} for value in (False, True, None, 0, 1, "false", "true", [], {})]
    for has_readback, consent in product((False, True), metadata):
        tools = conversation_functions(conversation_sentence_schema(ConversationSpeechEnum.OPTIONAL), [], has_readback)
        schema = next(
            tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == "schedule_callback"
        )
        value = {
            "intent": "other",
            "actions": [],
            "action": "stay",
            "sentences": [],
            "basis": "Условия перезвона",
            "caller_turn": 1,
            "callback": {**terms, **consent},
        }
        accepted = consent.get("all_terms_accepted")
        usable = type(accepted) is bool and "request_state" not in consent
        assert Draft202012Validator(schema).is_valid(value) is (usable and (has_readback or not accepted))
        proposed = conversation_function_turn(ConversationFunctionEnum.SCHEDULE, value, True)
        context = {"speech_permission": ConversationSpeechEnum.OPTIONAL}
        if has_readback:
            context["callback_read_back"] = {"turn": 0}
        if usable and accepted and not has_readback:
            with pytest.raises(ValidationError):
                ConversationDecision.model_validate(
                    {**sentence_turn_arguments(proposed), "basis": proposed["basis"]},
                    context=context,
                )
            continue
        decision = ConversationDecision.model_validate(
            {**sentence_turn_arguments(proposed), "basis": proposed["basis"]},
            context=context,
        )
        assert (decision.callback is not None) is usable
        if usable:
            assert decision.callback.request_state is (
                CallbackRequestEnum.CONFIRMED if accepted else CallbackRequestEnum.ACTIVE
            )
            assert decision.callback.request_turn == 1


def test_silence_requires_an_authoritative_platform_obligation():
    silent = _turn(intent="other", speech="")
    for context in (None, {"speech_permission": ConversationSpeechEnum.REQUIRED}):
        with pytest.raises(ValidationError):
            ConversationTurn.model_validate(silent, context=context)
    for permission in (ConversationSpeechEnum.ANSWER_ONLY, ConversationSpeechEnum.OPTIONAL):
        assert not ConversationTurn.model_validate(silent, context={"speech_permission": permission}).speech
        with pytest.raises(ValidationError):
            ConversationTurn.model_validate(_turn(speech=""), context={"speech_permission": permission})
    for speech in ("Поняла вас, спасибо.", "Стрижка стоит 1500 рублей."):
        value = _turn(intent="other", speech=speech)
        assert ConversationTurn.model_validate(value).speech == speech
        assert Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.REQUIRED)).is_valid(value)
        assert (
            ConversationTurn.model_validate(
                value,
                context={"speech_permission": ConversationSpeechEnum.OPTIONAL},
            ).speech
            == speech
        )
        assert Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.OPTIONAL)).is_valid(value)
        with pytest.raises(ValidationError):
            ConversationTurn.model_validate(value, context={"speech_permission": ConversationSpeechEnum.ANSWER_ONLY})
        assert not Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.ANSWER_ONLY)).is_valid(value)
        value["intent"] = "question"
        assert (
            ConversationTurn.model_validate(
                value,
                context={"speech_permission": ConversationSpeechEnum.ANSWER_ONLY},
            ).speech
            == speech
        )
        assert Draft202012Validator(conversation_turn_schema(ConversationSpeechEnum.ANSWER_ONLY)).is_valid(value)
