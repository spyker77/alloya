import pytest

from src.enums.telephony import MessageKindEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    _rewind_offset,
    asked_to_hold,
    asked_to_repeat,
    caller_transcript_delta,
    caller_turn_placement,
    is_meaningful_transcript,
    repeats_our_last_line,
    revises_last_caller,
    worth_searching,
)


@pytest.mark.parametrize("junk", ["", " ", "…", "м", "а", "?!", ". ."])
def test_junk_transcripts_are_not_meaningful(junk):
    assert is_meaningful_transcript(junk) is False


@pytest.mark.parametrize("real", ["да", "нет", "ага", "всё", "хочу записаться", "55", "5"])
def test_real_transcripts_are_meaningful(real):
    assert is_meaningful_transcript(real) is True


def test_message_input_creation():
    message = MessageInput(speaker=SpeakerEnum.CALLER, content="Hello")

    assert message.speaker == SpeakerEnum.CALLER
    assert message.content == "Hello"


def test_message_input_immutable():
    message = MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Hi")

    with pytest.raises(AttributeError):
        message.content = "Changed"


@pytest.mark.parametrize(
    "last_speaker,last_content,new_content,expected",
    [
        (SpeakerEnum.CALLER, "привет", "привет я не знаю", True),  # growing-prefix partial of one utterance
        (SpeakerEnum.CALLER, "привет", "привет", False),  # exact duplicate
        (SpeakerEnum.CALLER, "привет я не знаю", "привет", False),  # shorter — not an extension
        (SpeakerEnum.CALLER, "да", "нет, спасибо", False),  # genuinely new utterance
        (SpeakerEnum.ASSISTANT, "Здравствуйте", "Здравствуйте, чем помочь", False),  # only caller partials collapse
        (SpeakerEnum.CALLER, "а давай короче", "а а давай короче", True),  # prod: STT recovered a dropped head token
        (SpeakerEnum.CALLER, "запишите меня", "запишите меня пожалуйста на пятницу", True),  # tail growth
        (SpeakerEnum.CALLER, "хочу записаться", "я хочу записаться", True),  # head insertion
        (SpeakerEnum.CALLER, "да", "да, конечно, давайте", True),  # mid/tail growth around the original
        (SpeakerEnum.CALLER, "нет", "да", False),  # contradiction is never a revision
        (SpeakerEnum.CALLER, "и ещё вопрос", "да", False),  # unrelated shorter utterance
        (SpeakerEnum.CALLER, "Привет", "привет ещё раз", True),  # case-insensitive
        (SpeakerEnum.CALLER, "да", "да, конечно", True),  # STT added punctuation on the revision
        (SpeakerEnum.CALLER, "да,", "ну да конечно", True),  # punctuation on the OLD text, head insertion
    ],
    ids=[
        "growing_prefix",
        "exact_dup",
        "shorter",
        "new_utterance",
        "assistant_not_collapsed",
        "prod_head_token_recovered",
        "tail_growth",
        "head_insertion",
        "mid_growth",
        "contradiction",
        "unrelated_shorter",
        "case_insensitive",
        "punctuation_added",
        "punctuation_on_old_text",
    ],
)
def test_revises_last_caller(last_speaker, last_content, new_content, expected):
    last = MessageInput(speaker=last_speaker, content=last_content)

    assert revises_last_caller(last, new_content) is expected


@pytest.mark.parametrize(
    "new_content,expected",
    [
        ("а а давай короче", TurnPlacementEnum.OPEN_TURN),  # STT revision of the same utterance
        ("совсем другое", TurnPlacementEnum.NEW_TURN),  # unrelated text is never folded in
    ],
    ids=["revision", "unrelated"],
)
def test_caller_turn_placement(new_content, expected):
    last = MessageInput(speaker=SpeakerEnum.CALLER, content="а давай короче")

    assert caller_turn_placement(last, new_content) is expected


def test_a_reply_between_two_turns_keeps_them_apart():
    assistant_last = MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Записал вас на пятницу.")

    assert caller_turn_placement(assistant_last, "запишите меня на пятницу") is TurnPlacementEnum.NEW_TURN


def test_a_first_transcript_opens_a_new_turn():
    assert caller_turn_placement(None, "привет") is TurnPlacementEnum.NEW_TURN


def test_revises_last_caller_handles_empty():
    assert revises_last_caller(None, "привет") is False


@pytest.mark.parametrize(
    "method,args,expected_speaker,expected_content_parts",
    [
        # Basic message types.
        ("system_message", ("Test",), SpeakerEnum.SYSTEM, ["Test"]),
        ("caller_message", ("Hello",), SpeakerEnum.CALLER, ["Hello"]),
        ("assistant_message", ("Hi there",), SpeakerEnum.ASSISTANT, ["Hi there"]),
        # Tool calls.
        ("tool_call_message", ("hangup",), SpeakerEnum.TOOL_CALL, ["hangup"]),
        ("tool_call_message", ("hangup", '{"reason": "done"}'), SpeakerEnum.TOOL_CALL, ["hangup", "reason"]),
        # DTMF (inbound reception only).
        ("dtmf_input_message", ("1234",), SpeakerEnum.CALLER, ["DTMF", "1234"]),
        # Call lifecycle.
        ("hangup_request_message", (1,), SpeakerEnum.SYSTEM, ["завершение звонка", "попытка 1"]),
        ("transfer_message", ("+1234567890",), SpeakerEnum.SYSTEM, ["+1234567890"]),
        ("transfer_failed_message", ("Недопустимо",), SpeakerEnum.SYSTEM, ["Недопустимо"]),
        ("call_terminated_message", ("CA123",), SpeakerEnum.SYSTEM, ["завершён", "CA123"]),
        ("termination_error_message", ("Таймаут",), SpeakerEnum.SYSTEM, ["Ошибка завершения", "Таймаут"]),
        # Whisper.
        ("whisper_message", ("Offer discount",), SpeakerEnum.SYSTEM, ["Offer discount"]),
        ("handoff_message", ("Техподдержка",), SpeakerEnum.SYSTEM, ["Техподдержка"]),
        # Static messages.
        ("max_length_reached_message", (), SpeakerEnum.SYSTEM, ["максимальная длительность"]),
        ("emergency_failsafe_message", (), SpeakerEnum.SYSTEM, ["АВАРИЯ", "страховка"]),
    ],
)
def test_message_builder_methods(method, args, expected_speaker, expected_content_parts):
    message = getattr(MessageBuilder, method)(*args)

    assert message.speaker == expected_speaker
    for part in expected_content_parts:
        assert part.lower() in message.content.lower()


def test_rewind_offset_none():
    assert _rewind_offset(None) is None


def test_rewind_offset_large_value():
    result = _rewind_offset(AUDIO.OFFSET_REWIND_MS + 200)
    assert result == 200


def test_rewind_offset_exact_rewind():
    result = _rewind_offset(AUDIO.OFFSET_REWIND_MS)
    assert result == 0


def test_rewind_offset_smaller_than_rewind_clamps_to_zero():
    result = _rewind_offset(AUDIO.OFFSET_REWIND_MS - 100)
    assert result == 0


def test_rewind_offset_zero():
    assert _rewind_offset(0) == 0


def test_caller_message_with_offset_applies_rewind():
    offset = AUDIO.OFFSET_REWIND_MS + 300
    message = MessageBuilder.caller_message("hello", audio_offset_ms=offset)
    assert message.audio_offset_ms == 300


def test_caller_message_without_offset():
    message = MessageBuilder.caller_message("hello")
    assert message.audio_offset_ms is None


def test_assistant_message_with_offset_applies_rewind():
    offset = AUDIO.OFFSET_REWIND_MS + 150
    message = MessageBuilder.assistant_message("goodbye", audio_offset_ms=offset)
    assert message.audio_offset_ms == 150


def test_assistant_message_without_offset():
    message = MessageBuilder.assistant_message("goodbye")
    assert message.audio_offset_ms is None


def test_tool_result_message_short_not_truncated():
    message = MessageBuilder.tool_result_message("search", "found 3 results")
    assert "..." not in message.content


def test_tool_result_message_long_truncated():
    long_result = "x" * 300
    message = MessageBuilder.tool_result_message("search", long_result)
    assert message.content.endswith("...")


def test_tool_result_message_exact_200_chars_not_truncated():
    result = "a" * 200
    message = MessageBuilder.tool_result_message("tool", result)
    assert "..." not in message.content


def test_tool_result_message_201_chars_truncated():
    result = "a" * 201
    message = MessageBuilder.tool_result_message("tool", result)
    assert "..." in message.content


@pytest.mark.parametrize(
    "method,args,expected_kind",
    [
        ("caller_message", ("Hello",), MessageKindEnum.SPEECH),
        ("assistant_message", ("Hi",), MessageKindEnum.SPEECH),
        ("transfer_message", ("+1234567890",), MessageKindEnum.HANDOVER),
        ("transfer_failed_message", ("Недопустимо",), MessageKindEnum.HANDOVER_FAILED),
        ("handoff_message", ("Техподдержка",), MessageKindEnum.HANDOFF),
        ("whisper_message", ("Offer discount",), MessageKindEnum.WHISPER),
        ("call_terminated_message", ("CA123",), MessageKindEnum.INTERNAL),
        ("emergency_failsafe_message", (), MessageKindEnum.INTERNAL),
        ("tool_result_message", ("search", "ok"), MessageKindEnum.INTERNAL),
        ("tool_call_message", ("yclients_book",), MessageKindEnum.INTERNAL),
        ("hangup_request_message", (1,), MessageKindEnum.INTERNAL),
        ("max_length_reached_message", (), MessageKindEnum.INTERNAL),
        ("termination_error_message", ("Таймаут",), MessageKindEnum.INTERNAL),
    ],
)
def test_message_kind_is_structural_not_a_prefix(method, args, expected_kind):
    message = getattr(MessageBuilder, method)(*args)

    assert message.kind == expected_kind
    assert "[" not in message.content[:1]


def test_no_builder_leaves_a_non_conversational_line_as_speech():
    conversational = {SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT}
    factories = [
        ("tool_call_message", ("book",)),
        ("tool_result_message", ("book", "ok")),
        ("hangup_request_message", (1,)),
        ("transfer_message", ("+79995556677",)),
        ("transfer_failed_message", ("boom",)),
        ("call_terminated_message", ("CA1",)),
        ("termination_error_message", ("boom",)),
        ("handoff_message", ("Техподдержка",)),
        ("whisper_message", ("тише",)),
        ("max_length_reached_message", ()),
        ("emergency_failsafe_message", ()),
    ]
    for name, args in factories:
        message = getattr(MessageBuilder, name)(*args)
        if message.speaker not in conversational:
            assert message.kind is not MessageKindEnum.SPEECH


def _caller(text: str) -> MessageInput:
    return MessageBuilder.caller_message(text)


def _assistant(text: str) -> MessageInput:
    return MessageBuilder.assistant_message(text)


def test_a_provider_that_repeats_an_answered_utterance_only_commits_what_is_new():
    history = [_caller("привет расскажи чем ты можешь помочь"), _assistant("Я могу принимать звонки.")]

    delta = caller_transcript_delta(history, "привет расскажи чем ты можешь помочь а сколько это стоит")

    assert delta == "а сколько это стоит"


def test_a_verbatim_repeat_after_our_reply_is_dropped_entirely():
    history = [_caller("есть партнерская программа"), _assistant("Да, есть.")]

    assert caller_transcript_delta(history, "есть партнерская программа") == ""


def test_a_growing_prefix_on_the_open_turn_is_left_to_the_replace_path():
    history = [_assistant("Здравствуйте!"), _caller("привет")]

    assert caller_transcript_delta(history, "привет как дела") == "привет как дела"


def test_an_unrelated_utterance_after_our_reply_is_kept_whole():
    history = [_caller("сколько стоит"), _assistant("Девять тысяч.")]

    assert caller_transcript_delta(history, "а есть скидки") == "а есть скидки"
    assert caller_transcript_delta([], "первое слово") == "первое слово"


@pytest.mark.parametrize(
    ("text", "searchable"),
    [
        ("сколько стоит окрашивание в один тон", True),
        ("а дегенерация", False),
        ("мы занимаемся", False),
        ("ну э-э вот", False),
        ("есть ли у вас парковка", True),
        ("запись на 15 марта", True),
    ],
)
def test_only_a_real_question_is_worth_a_knowledge_search(text, searchable):
    assert worth_searching(text) is searchable


LINE = "Расскажите подробнее, чем именно занимается ваш бизнес — подскажу, как Аллоя поможет именно вам."


@pytest.mark.parametrize(
    ("streamed", "repeat"),
    [
        (LINE, True),
        ("Не совсем поняла. " + LINE, True),
        ("Расскажите, чем занимается ваш бизнес, и я подскажу, как Аллоя поможет.", False),
        ("Понял.", False),
    ],
)
def test_a_reply_is_a_repeat_only_when_it_is_our_previous_sentence_again(streamed, repeat):
    assert repeats_our_last_line(streamed, LINE) is repeat


@pytest.mark.parametrize("caller", ["повторите", "ещё раз, пожалуйста", "что?", "плохо слышно", "не расслышал"])
def test_a_request_to_repeat_is_recognised(caller):
    assert asked_to_repeat(caller) is True


def test_an_ordinary_line_is_not_a_request_to_repeat():
    assert asked_to_repeat("хочу записаться на стрижку") is False


@pytest.mark.parametrize(
    "caller", ["секундочку, посмотрю календарь", "подождите, спрошу жену", "сейчас гляну", "не вешайте трубку"]
)
def test_a_request_to_wait_is_recognised(caller):
    assert asked_to_hold(caller) is True


@pytest.mark.parametrize("caller", ["хочу записаться на стрижку", "в пять минут шестого", "до свидания"])
def test_an_ordinary_line_is_not_a_request_to_wait(caller):
    assert asked_to_hold(caller) is False
