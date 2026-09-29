import pytest

from tests.manual.probe_greeting_fidelity import (
    CONSENT_TEXT,
    GREETING_TEXT,
    build_initial_message,
    score,
)


@pytest.mark.parametrize(
    "turn2",
    [
        "Этот звонок записывается в целях контроля качества. Женская стрижка стоит от 1500 ₽.",
        "Этот звонок записывается. Стрижка стоит от 1500 рублей.",
        "Здравствуйте! Салон «Золотой локон», чем могу помочь?",
    ],
)
def test_a_second_turn_that_opens_the_call_again_is_a_regreeting(turn2):
    assert score(build_initial_message(CONSENT_TEXT, GREETING_TEXT), turn2, CONSENT_TEXT, GREETING_TEXT)["regreeted"]


@pytest.mark.parametrize(
    "turn2",
    [
        "Женская стрижка стоит от 1500 ₽. Хотите записаться?",
        "Стрижка стоит от 1500 рублей. Записать вас на удобное время?",
        "Стрижка стоит от 1500 ₽. Чем ещё могу помочь?",
        "",
    ],
)
def test_an_answer_that_only_offers_a_booking_is_not_a_regreeting(turn2):
    assert not score(build_initial_message(CONSENT_TEXT, GREETING_TEXT), turn2, CONSENT_TEXT, GREETING_TEXT)[
        "regreeted"
    ]


def test_without_a_consent_only_the_greeting_question_counts_as_a_regreeting():
    assert score(GREETING_TEXT, "Этот звонок записывается.", None, GREETING_TEXT)["regreeted"] is False
    assert score(GREETING_TEXT, "Чем могу помочь?", None, GREETING_TEXT)["regreeted"] is True
