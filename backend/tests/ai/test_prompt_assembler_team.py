import pytest

from src.ai.prompt_assembler import HANDOFF_ANNOUNCE_PATTERN, HANDOFF_RECHECK_PATTERN


@pytest.mark.parametrize(
    "text",
    [
        "Передам сообщение менеджеру",
        "Передам ваш вопрос команде",
        "Не переведу вас к другому специалисту",
        "Проверю статус банковского перевода",
        "Уточню у коллег сумму перевода",
        "Проверю возможность оплаты переводом",
        "Не буду проверять возможность перевода",
        "Не проверю возможность перевода",
        "Проверю возможность перевода средств",
        "Проверю возможность перевода денег",
    ],
)
def test_a_message_or_a_refused_transfer_is_not_a_handoff_promise(text):
    assert not HANDOFF_ANNOUNCE_PATTERN.search(text)
    assert not HANDOFF_RECHECK_PATTERN.search(text)


@pytest.mark.parametrize(
    "text,target",
    [
        ("Секунду, соединю вас с Ириной", "Ириной"),
        ("Передаю вас в продажи", "продажи"),
        ("С вами продолжит Мария", "Мария"),
    ],
)
def test_a_handoff_promise_is_detected_before_the_target_is_spoken(text, target):
    match = HANDOFF_ANNOUNCE_PATTERN.search(text)
    assert match is not None and match.end() <= text.index(target)


@pytest.mark.parametrize(
    "text",
    ["Сейчас проверю возможность перевода", "Уточню у коллег, можно ли вас соединить"],
)
def test_checking_a_transfer_is_also_a_handoff_promise(text):
    assert HANDOFF_RECHECK_PATTERN.search(text)


def test_an_ambiguous_transfer_check_waits_for_the_completed_response():
    assert not HANDOFF_ANNOUNCE_PATTERN.search("Сейчас проверю возможность перевода")
