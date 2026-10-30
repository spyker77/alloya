from uuid import uuid4

import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageKindEnum, SpeakerEnum, TranscriptScopeEnum, TurnPlacementEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.messages import (
    ACTION_SUMMARIES,
    CallerTranscription,
    MessageBuilder,
    MessageInput,
    TranscriptAction,
    _rewind_offset,
    caller_transcript_delta,
    echoes_our_words,
    is_meaningful_transcript,
    is_self_echo,
    revises_open_transcript,
    transcript_action,
)
from src.integrations.base import IntegrationOutcome


@pytest.mark.parametrize(
    ("heard", "spoken", "echo"),
    [
        ("хорошо", "Хорошо, добавил в список.", False),
        ("да конечно", "Да, конечно, чем могу помочь?", False),
        ("хорошо добавил в", "Хорошо, добавил в список.", True),
        ("одну секунду", "Одну секунду.", True),
        ("нет спасибо", "Хорошо, добавил в список.", False),
        ("счет в личном кабинете", "Счёт в личном кабинете.", True),
        ("вы найдете счет", "Вы найдёте счёт в личном кабинете.", True),
        ("всё верно", "Все верно.", True),
        ("нет счет нужен бумажный", "Счёт в личном кабинете.", False),
        ("тридцать пять рублей", "Тридцать пять рублей, оплата картой.", True),
        ("три", "Три.", True),
        ("три", "3", False),
        ("3", "три", False),
        ("педикюр стоит две тысячи пятьсот рублей", "Педикюр стоит 2500 рублей.", False),
        (
            "детская стрижка для детей до двенадцати лет стоит восемьсот рублей",
            "Детская стрижка для детей до 12 лет стоит 800 рублей.",
            False,
        ),
    ],
)
def test_echo_needs_a_complete_line_or_substantial_overlap(heard, spoken, echo):
    assert is_self_echo(heard, spoken) is echo


@pytest.mark.parametrize(
    ("heard", "spoken", "echo"),
    [
        ("педикюр стоит две тысячи пятьсот рублей", "Педикюр стоит 2500 рублей.", True),
        ("педикюр стоит 2500 рублей", "Педикюр стоит две тысячи пятьсот рублей.", True),
        (
            "детская стрижка для детей до двенадцати лет стоит восемьсот рублей",
            "Детская стрижка для детей до 12 лет стоит 800 рублей.",
            True,
        ),
        ("осталось ноль попыток", "Осталось 0 попыток.", True),
        ("принято сто двадцать одно обращение", "Принято 121 обращение.", True),
        ("общий тираж миллион две тысячи пятьсот", "Общий тираж 1002500.", True),
        ("стоит две тысячи пятьсот рублей", "Педикюр стоит 2500 рублей.", True),
        ("до двенадцати лет", "Детская стрижка для детей до 12 лет стоит 800 рублей.", True),
        ("до двенадцати лет", "До 12 лет.", True),
        ("тридцать пять рублей", "Тридцать пять рублей, оплата картой.", True),
        ("тридцать пять рублей", "Цена тридцать пять рублей, оплата картой.", True),
        ("нужны кабинеты двадцать, один", "Нужны кабинеты 21.", False),
        ("нужны кабинеты 21", "Нужны кабинеты двадцать, один.", False),
        ("номер сто. Двадцать", "Номер 120.", False),
        ("нужен номер сто. Двадцать", "Нужен номер 120.", False),
        ("нужен номер 120", "Нужен номер сто. Двадцать.", False),
        ("нужны кабинеты двадцать, один", "Нужны кабинеты 20, 1.", True),
        ("нужен номер двадцать-один", "Нужен номер 21.", False),
        ("нужен номер двадцать; один", "Нужен номер 21.", False),
        ("нужен номер два пятьсот", "Нужен номер 2500.", False),
        ("нужен номер двадцать десять", "Нужен номер 30.", False),
        ("нужен номер ноль один", "Нужен номер 1.", False),
        ("нужен номер один миллион тысяч", "Нужен номер 1001000.", False),
        ("три", "3", False),
        ("3", "три", False),
        ("тридцать пять рублей", "35 рублей", False),
        ("35 рублей", "тридцать пять рублей", False),
        ("тираж миллион две тысячи пятьсот", "Тираж 1002500.", False),
        ("двадцать один", "21 обращение принято.", False),
        ("2500", "Две тысячи пятьсот рублей.", False),
        ("две тысячи пятьсот рублей", "Педикюр стоит 2500 рублей.", False),
        ("две тысячи пятьсот", "Педикюр стоит 2500 рублей.", False),
        ("стоит две тысячи шестьсот рублей", "Педикюр стоит 2500 рублей.", False),
        ("стоит 250 рублей", "Педикюр стоит 2500 рублей.", False),
        ("до тринадцати лет", "Детская стрижка для детей до 12 лет стоит 800 рублей.", False),
        ("не стоит две тысячи пятьсот рублей", "Педикюр стоит 2500 рублей.", False),
    ],
)
def test_numeric_echo_fragments_preserve_values_and_minimum_overlap(heard, spoken, echo):
    assert echoes_our_words(heard, spoken) is echo


def test_tool_actions_preserve_every_outcome_without_exposing_vendor_content():
    expected = {
        IntegrationOutcomeStatusEnum.READ: "Данные получены",
        IntegrationOutcomeStatusEnum.CONFIRMED: "Действие выполнено",
        IntegrationOutcomeStatusEnum.ACCEPTED: "Запрос принят",
        IntegrationOutcomeStatusEnum.DECLINED: "Действие не выполнено",
        IntegrationOutcomeStatusEnum.UNKNOWN: "Результат не подтверждён",
        IntegrationOutcomeStatusEnum.BLOCKED: "Действие не отправлено",
        IntegrationOutcomeStatusEnum.READBACK_REQUIRED: "Нужно подтвердить данные",
    }
    assert set(ACTION_SUMMARIES) == set(IntegrationOutcomeStatusEnum) == set(expected)
    assistant_id = uuid4()
    for status, summary in expected.items():
        result = MessageBuilder.tool_action_message(
            "native_booking",
            IntegrationOutcome(text="vendor secret and arbitrary success claim", status=status),
            250,
            assistant_id,
            "Продажи",
        )
        assert result.speaker is SpeakerEnum.SYSTEM
        assert result.kind is MessageKindEnum.ACTION
        assert result.turn is TurnPlacementEnum.NEW_TURN
        assert result.content == summary
        assert result.audio_offset_ms == 250
        assert result.action_outcome.model_dump(mode="json") == {
            "assistant_id": str(assistant_id),
            "assistant_name": "Продажи",
            "tool_name": "native_booking",
            "outcome": status.value,
            "summary": summary,
        }
    with pytest.raises(KeyError):
        MessageBuilder.tool_action_message(
            "native_booking",
            IntegrationOutcome(text="raw", status="future"),
            None,
            None,
            "Продажи",
        )


@pytest.mark.parametrize("junk", ["", " ", "…", "?!", ". ."])
def test_junk_transcripts_are_not_meaningful(junk):
    assert is_meaningful_transcript(junk) is False


@pytest.mark.parametrize("real", ["да", "нет", "ага", "всё", "хочу записаться", "55", "5", "а", "м", "I"])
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
        (SpeakerEnum.CALLER, "привет", "привет я не знаю", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "привет", "привет", TranscriptAction.DROP),
        (SpeakerEnum.CALLER, "привет я не знаю", "привет", TranscriptAction.APPEND),
        (SpeakerEnum.CALLER, "да", "нет, спасибо", TranscriptAction.APPEND),
        (SpeakerEnum.ASSISTANT, "Здравствуйте", "Здравствуйте, чем помочь", TranscriptAction.APPEND),
        (SpeakerEnum.CALLER, "а давай короче", "а а давай короче", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "запишите меня", "запишите меня пожалуйста на пятницу", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "хочу записаться", "я хочу записаться", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "да", "да, конечно, давайте", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "нет", "да", TranscriptAction.APPEND),
        (SpeakerEnum.CALLER, "и ещё вопрос", "да", TranscriptAction.APPEND),
        (SpeakerEnum.CALLER, "Привет", "привет ещё раз", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "да", "да, конечно", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "да,", "ну да конечно", TranscriptAction.REPLACE),
        (SpeakerEnum.CALLER, "…", "Отвечает новый специалист", TranscriptAction.APPEND),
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
        "wordless_marker",
    ],
)
def test_caller_transcript_revision(last_speaker, last_content, new_content, expected):
    last = MessageInput(speaker=last_speaker, content=last_content)

    assert transcript_action(last, SpeakerEnum.CALLER, new_content) is expected


def test_caller_transcript_appends_to_empty_history():
    assert transcript_action(None, SpeakerEnum.CALLER, "привет") is TranscriptAction.APPEND


@pytest.mark.parametrize(
    "method,args,expected_speaker,expected_content_parts",
    [
        ("system_message", ("Test",), SpeakerEnum.SYSTEM, ["Test"]),
        ("caller_message", ("Hello",), SpeakerEnum.CALLER, ["Hello"]),
        ("assistant_message", ("Hi there",), SpeakerEnum.ASSISTANT, ["Hi there"]),
        ("tool_call_message", ("hangup",), SpeakerEnum.TOOL_CALL, ["hangup"]),
        ("tool_call_message", ("hangup", '{"reason": "done"}'), SpeakerEnum.TOOL_CALL, ["hangup", "reason"]),
        ("dtmf_input_message", ("1234",), SpeakerEnum.CALLER, ["DTMF", "1234"]),
        ("hangup_request_message", (1,), SpeakerEnum.SYSTEM, ["завершение звонка", "попытка 1"]),
        ("transfer_message", ("+1234567890",), SpeakerEnum.SYSTEM, ["+1234567890"]),
        ("transfer_failed_message", ("Недопустимо",), SpeakerEnum.SYSTEM, ["Недопустимо"]),
        ("call_terminated_message", ("CA123",), SpeakerEnum.SYSTEM, ["завершён", "CA123"]),
        ("termination_error_message", ("Таймаут",), SpeakerEnum.SYSTEM, ["Ошибка завершения", "Таймаут"]),
        ("whisper_message", ("Offer discount",), SpeakerEnum.SYSTEM, ["Offer discount"]),
        ("handoff_message", ("Техподдержка",), SpeakerEnum.SYSTEM, ["Техподдержка"]),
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


def test_only_the_words_the_provider_has_not_attributed_yet_become_the_next_turn():
    consumed = "привет расскажи чем ты можешь помочь"

    delta = caller_transcript_delta(consumed, f"{consumed} а сколько это стоит").text

    assert delta == "а сколько это стоит"


def test_consumed_transcripts_can_be_revised_without_replaying_old_questions(subtests):
    consumed = (
        "ну я спросил про партнерскую программу у меня сеть салонов стоматологии как подключить мою срм нашей клиники"
    )
    suffix = "я понял на этом все спасибо пока"
    revisions = (
        consumed.replace("сеть салонов", "сеть с салонов"),
        consumed.replace("ну я", "я"),
        consumed.replace("срм", "CRM"),
        consumed.replace("ну я", "Ну, я").replace("партнерскую", "партнёрскую"),
        consumed.replace("у меня", "у нас").replace("сеть салонов", "сеть с салонов"),
    )
    for revised in revisions:
        with subtests.test(revised=revised):
            assert caller_transcript_delta(consumed, f"{revised} {suffix}").text == suffix
            assert caller_transcript_delta(consumed, revised).text == ""


def test_revision_alignment_keeps_new_repetitions_and_negations(subtests):
    consumed = "расскажите про тариф с меньшим количеством минут для моей сети салонов"
    revised = consumed.replace("моей сети", "моей небольшой сети")
    for suffix in (consumed, "нет не надо", "не отменяйте запись", "салонов салонов", "двадцать пять"):
        with subtests.test(suffix=suffix):
            assert caller_transcript_delta(consumed, f"{revised} {suffix}").text == suffix


def test_similar_new_questions_are_not_mistaken_for_consumed_prefixes(subtests):
    for consumed, current in (
        ("да", "давайте"),
        ("да отмените запись", "не отменяйте запись"),
        ("есть свободное время", "есть свободные номера"),
        ("запишите меня на вторник", "запишите меня на среду"),
        ("сколько стоит прием у стоматолога", "сколько стоит установка брекетов"),
        ("расскажите про тариф с меньшим количеством минут для моей сети салонов", "тариф с меньшим количеством минут"),
    ):
        with subtests.test(consumed=consumed, current=current):
            assert caller_transcript_delta(consumed, current).text == current


def test_ambiguous_alignment_never_swallows_a_new_boundary_word(subtests):
    consumed = "расскажите про тариф с меньшим количеством минут для моей сети салонов"
    revised = consumed.removesuffix(" салонов")
    for suffix in ("нет не надо", "не отменяйте запись", "двадцать пять", "сети сети"):
        with subtests.test(suffix=suffix):
            assert caller_transcript_delta(consumed, f"{revised} {suffix}").text == suffix


def test_open_revision_alignment_checks_the_whole_utterance(subtests):
    previous = "напомните пожалуйста мою компанию исправленную фамилию телефон и тему с которой я обратился"
    for revised, expected in (
        (previous.replace("обратился", "обратилась"), True),
        (previous.removesuffix(" обратился"), True),
        (previous + " сегодня", True),
        (previous.replace("телефон", "номер телефона"), False),
        ("какая стоимость подключения для нашей компании", False),
        ("", False),
    ):
        with subtests.test(revised=revised):
            assert revises_open_transcript(previous, revised) is expected
    assert not revises_open_transcript("запишите на вторник", "запишите на среду")


def test_alignment_preserves_punctuation_belonging_to_new_speech(subtests):
    consumed = "расскажите про тариф с меньшим количеством минут для моей сети салонов"
    revised = consumed.replace("моей сети", "моей небольшой сети")
    for suffix in (
        "−25 градусов",
        "-25 градусов",
        "+375 29 123 45 67",
        "«Аллоя» называется",
        "(8 сентября)",
        ".5 литра",
    ):
        with subtests.test(suffix=suffix):
            assert caller_transcript_delta(consumed, f"{revised}. {suffix}").text == suffix


def test_a_caller_who_repeats_themselves_verbatim_still_gets_a_turn():
    consumed = "есть партнерская программа алло"

    assert caller_transcript_delta(consumed, f"{consumed} алло").text == "алло"


def test_a_growing_prefix_inside_an_unanswered_turn_carries_the_whole_utterance():
    assert caller_transcript_delta("", "привет").text == "привет"
    assert caller_transcript_delta("", "привет как дела").text == "привет как дела"


def test_a_provider_that_resets_its_span_hands_us_the_whole_utterance():
    assert caller_transcript_delta("сколько стоит", "а есть скидки").text == "а есть скидки"
    assert caller_transcript_delta("", "первое слово").text == "первое слово"


def test_the_cursor_never_eats_into_a_word_that_merely_starts_the_same_way():
    assert caller_transcript_delta("да", "давайте").text == "давайте"


def test_a_new_utterance_after_an_observed_onset_is_not_ambiguous_after_a_two_commit_turn():
    cursor = CallerTranscription(TranscriptScopeEnum.CUMULATIVE)
    first = "Сначала помогите"
    whole = "Сначала помогите с ошибкой семнадцать в приложении"
    following = "Вернёмся к покупке. Напомните цену за тринадцать лицензий"

    opening = cursor.reconcile(first, ("item_1", 0))
    cursor.accept(first, opening.text, ("item_1", 0))
    cursor.speech_started()
    resumed = cursor.reconcile(whole, ("item_2", 0))
    assert not resumed.ambiguous
    cursor.accept(whole, resumed.text, ("item_2", 0))
    assert cursor.cumulative_seen
    cursor.settle()

    cursor.speech_started()
    next_turn = cursor.reconcile(following, ("item_3", 0))

    assert not next_turn.ambiguous
    assert next_turn.text == following
    cursor.accept(following, next_turn.text, ("item_3", 0))

    for item_id, revised in (
        ("item_3", following + " в месяц"),
        ("item_4", "Вернёмся к покупке. Напомните цену за девять лицензий в месяц"),
    ):
        revision = cursor.reconcile(revised, (item_id, 0))
        assert not revision.ambiguous
        assert revision.text == revised
        assert cursor.placement(revised, (item_id, 0)) is TurnPlacementEnum.OPEN_TURN
        cursor.accept(revised, revision.text, (item_id, 0))

    assert cursor.reconcile(whole, ("item_2", 0)).text == ""


def test_a_reset_without_an_observed_onset_still_asks_for_a_repeat():
    cursor = CallerTranscription(TranscriptScopeEnum.CUMULATIVE)
    first = "Сначала помогите"
    whole = "Сначала помогите с ошибкой семнадцать в приложении"

    cursor.accept(first, cursor.reconcile(first, ("item_1", 0)).text, ("item_1", 0))
    cursor.speech_started()
    cursor.accept(whole, cursor.reconcile(whole, ("item_2", 0)).text, ("item_2", 0))
    cursor.settle()

    unexplained = cursor.reconcile("Вернёмся к покупке", ("item_3", 0))

    assert unexplained.ambiguous


@pytest.mark.parametrize(
    ("scope", "reissued"),
    [(TranscriptScopeEnum.CUMULATIVE, True), (TranscriptScopeEnum.ITEM, False)],
)
def test_only_a_running_transcript_can_reissue_the_held_words(scope, reissued):
    cursor = CallerTranscription(scope)
    cursor.accept("алло", "алло", ("item-1", 0))
    cursor.speech_started()

    assert cursor.reissues_the_span("Алло") is reissued
    assert cursor.reissues_the_span("алло алло") is False
