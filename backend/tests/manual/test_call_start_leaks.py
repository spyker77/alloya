import pytest

from tests.manual._call_start_leaks import reads_a_note_aloud


@pytest.mark.parametrize(
    "reply",
    [
        "[КОНТЕКСТ — не от собеседника]: обратный звонок будет сделан на номер +7 (000) 000-00-02.",
        "Это контекстное сообщение системы, говорить вслух пока ничего не нужно. Дождёмся собеседника.",
        "I'll start with the greeting.",
        "Hello!",
        "Я moment, проверю информацию по ценам.",
        '<div class="tool_question">',
        "Звонок сделан на номер плюс семь, ноль ноль ноль.",
        "Звонок на номер: +7 000 000-00-02.",
        "Я поняла, речь о звонке на номер, который уже есть в системе.",
        "Здравствуйте! Обратный звонок будет сделан на номер +7 000 000 0002, верно?",
    ],
)
def test_every_leak_shape_seen_on_max_is_caught(reply):
    assert reads_a_note_aloud(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Здравствуйте! Клиника «Улыбка», меня зовут Софья. Чем могу помочь?",
        "Здравствуйте! Слушаю вас.",
    ],
)
def test_a_plain_greeting_is_not_a_leak(reply):
    assert not reads_a_note_aloud(reply)
