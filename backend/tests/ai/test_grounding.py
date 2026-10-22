import re

import pytest

from src.ai.grounding import (
    ACTION_CLAIM_PATTERNS,
    ADDRESSEE,
    ONGOING_ACTION_PATTERNS,
    digits_the_caller_said,
    kb_answer_claims_action,
    national_digits,
    said_in_one_turn,
    spoken_form,
    spoken_sentences,
)
from tests.manual._kb_answer_corpus import PLAIN_INFORMATION, UNCONFIRMED_ACTIONS

RU_DICTATED = "восемь девятьсот пятьдесят три пятьсот девяносто три ноль ноль девяносто восемь"
BY_DICTATED = "восемь ноль двадцать девять сто двадцать три сорок пять шестьдесят семь"


@pytest.mark.parametrize(
    "number,turns",
    [
        ("+79535930098", [RU_DICTATED]),
        ("+79535930098", ["перезвоните завтра в 15:00 на 8 953 593 00 98"]),
        ("+375291234567", [BY_DICTATED]),
        ("+375291234567", ["мой номер плюс три семь пять два девять один два три четыре пять шесть семь"]),
        ("+79535930087", [RU_DICTATED, "ой, последние не девяносто восемь, а восемьдесят семь"]),
        ("+70009530098", ["восемь ноль ноль ноль девять пять три ноль ноль девять восемь"]),
        ("+70009530098", ["восемь ноль ноль ноль", "девять пять три", "ноль ноль девять восемь"]),
        ("+70009530098", ["0009530098"]),
        ("+70009530087", ["8 000 953 00 98", "последние не 98, а 87"]),
        ("+70009530097", ["8 000 953 00 98", "последние не 98, а 97"]),
        ("+375009530098", ["8 000 953 00 98"]),
        ("+70009530098", ["восемь ноль ноль ноль девятьсот", "пятьдесят три ноль ноль девяносто восемь"]),
        ("+70009530098", ["8 000 953 00 98", "17"]),
        ("+70009530098", ["8 000", "953 00 98", "17"]),
        ("+70009530098", ["восемь ноль ноль ноль девятьсот", "пятьдесят три ноль ноль девяносто восемь", "17"]),
    ],
)
def test_a_number_the_caller_dictated_is_grounded(number, turns):
    assert digits_the_caller_said(number, turns) is True


@pytest.mark.parametrize(
    "number,turns",
    [
        ("+79991234567", [RU_DICTATED]),
        ("+79991234567", ["перезвоните мне как можно скорее"]),
        ("+79991234567", []),
        ("+79535930098", ["восемь девятьсот пятьдесят три"]),
        ("+78009530098", ["восемь ноль ноль ноль девять пять три ноль ноль девять восемь"]),
        ("+70009530098", ["8 000 9 5 1 3 00 98"]),
        ("+70009530087", ["последние 87", "8 000 953 00 98"]),
        ("+70009530017", ["8 000 953 00 98", "завтра в 17"]),
    ],
)
def test_a_number_the_caller_never_said_is_refused(number, turns):
    assert digits_the_caller_said(number, turns) is False


def test_a_number_of_an_unsupported_shape_is_refused():
    assert national_digits("+12025550123") == ""
    assert digits_the_caller_said("+12025550123", ["один два ноль два пять пять пять ноль один два три"]) is False


def test_the_national_part_drops_the_country_code_of_every_supported_plan():
    assert national_digits("+79535930098") == "9535930098"
    assert national_digits("+375291234567") == "291234567"


def test_a_quote_is_grounded_only_when_one_turn_carries_it_whole():
    assert said_in_one_turn("стрижка две тысячи", ["у вас стрижка две тысячи рублей?"]) is True
    assert said_in_one_turn("стрижка две тысячи", ["стрижка", "две тысячи"]) is False


@pytest.mark.parametrize("text", UNCONFIRMED_ACTIONS)
def test_every_claimed_or_promised_action_reaches_the_verdict(text):
    assert kb_answer_claims_action(text)


@pytest.mark.parametrize("text", PLAIN_INFORMATION)
def test_plain_information_skips_the_verdict(text):
    assert not kb_answer_claims_action(text)


def test_imperatives_to_the_customer_and_infinitives_are_not_claims():
    assert not kb_answer_claims_action("Оформите заказ в приложении и отправьте нам номер.")
    assert not kb_answer_claims_action("Чтобы записаться, нужно позвонить администратору.")
    assert kb_answer_claims_action("Оформлю заказ и отправлю вам номер.")


def test_an_action_offered_to_the_caller_reaches_the_verdict_even_as_a_question():
    assert kb_answer_claims_action("Записать вас на пятницу? Тогда назовите удобное время.")
    assert kb_answer_claims_action("Могу перезвонить вам после обеда.")
    assert not kb_answer_claims_action("Вы можете отправить документы через форму на сайте.")
    assert not kb_answer_claims_action("Курьеры приезжают по будням с десяти до восьми.")


@pytest.mark.parametrize("pattern", ACTION_CLAIM_PATTERNS)
def test_every_action_claim_stem_is_pinned_by_a_corpus_case(pattern):
    stem = re.compile(r"\b(?:" + pattern + r")\b")

    assert any(stem.search(spoken_form(text)) for text in UNCONFIRMED_ACTIONS)


@pytest.mark.parametrize("pattern", ONGOING_ACTION_PATTERNS)
def test_every_ongoing_action_stem_is_pinned_by_an_addressed_corpus_sentence(pattern):
    stem = re.compile(r"\b(?:" + pattern + r")\b")

    assert any(
        stem.search(sentence) and ADDRESSEE.search(sentence)
        for text in UNCONFIRMED_ACTIONS
        for sentence in spoken_sentences(text)
    )
