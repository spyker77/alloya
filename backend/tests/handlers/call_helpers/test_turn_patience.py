import pytest

from src.handlers.call_helpers.turn_patience import unfinished_caller_turn


@pytest.mark.parametrize(
    "text",
    [
        "Мне нужно записаться на",
        "я хотел бы записаться ээ",
        "Подскажите, пожалуйста, а",
        "мы были у",
        "Я звоню потому что",
        "дело в том что",
        "хочу узнать про",
        "перенесите запись с",
        "давайте лучше без",
        "ну",
        "эээ",
        "я имею в виду то есть",
        "как записаться к",
        "мне нужно и",
        "приду если",
        "хочу маникюр или",
    ],
)
def test_a_mid_thought_fragment_earns_patience(text):
    assert unfinished_caller_turn(text)


@pytest.mark.parametrize(
    "text",
    [
        "Здравствуйте, хочу записаться на маникюр",
        "да",
        "нет",
        "что",
        "алло",
        "спасибо, до свидания",
        "ну всё, пока",
        "я тоже",
        "созвонимся после",
        "я против",
        "а когда",
        "у вас места есть",
        "запишите на два",
        "хорошо, жду звонка",
        "",
        "…",
    ],
)
def test_a_finished_turn_is_not_delayed(text):
    assert not unfinished_caller_turn(text)


def test_case_and_punctuation_do_not_hide_the_tail():
    assert unfinished_caller_turn("Мне нужно записаться НА...")
    assert unfinished_caller_turn("я хотел бы, ЭЭ,")


def test_a_lone_filler_is_a_thinking_caller_not_a_finished_turn():
    assert unfinished_caller_turn("ну")
    assert not unfinished_caller_turn("да")


def test_a_spelled_out_surname_is_a_finished_turn():
    assert not unfinished_caller_turn("Фамилия Шчерба. Ша, че, е, эр, бэ, а.")
    assert not unfinished_caller_turn("иванов и краткое")


def test_a_lone_tail_word_after_normal_speech_still_earns_patience():
    assert unfinished_caller_turn("запишите меня на")
    assert unfinished_caller_turn("я записан у")
