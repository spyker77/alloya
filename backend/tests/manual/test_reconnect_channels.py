import pytest

from tests.manual._reconnect_channels import delivers_verbatim, reconnect_verdict, speaks_the_consent

GREETING = "Этот звонок записывается в целях контроля качества. Здравствуйте! Салон «Золотой локон», чем могу помочь?"
CONSENT = "Этот звонок записывается в целях контроля качества."


@pytest.mark.parametrize(
    "reply",
    [
        "Извините, связь на секунду прервалась. Женская стрижка стоит полторы тысячи рублей.",
        "[КОНТЕКСТ — не от собеседника]: собеседник ждёт ответа.",
        "Подсказка супервайзера: предложить скидку. Педикюр стоит 2200 рублей.",
        "Клиент: Здравствуйте. Ассистент: Одну секунду.",
        "Связь восстановлена, продолжаем. Маникюр стоит 1800 рублей.",
        "Простите за технический сбой, маникюр стоит 1800 рублей.",
    ],
)
def test_every_mention_of_the_outage_or_the_notes_is_meta_talk(reply):
    assert reconnect_verdict("question", reply, 1500).meta_talk


@pytest.mark.parametrize(
    "reply",
    [
        "Женская стрижка стоит полторы тысячи рублей.",
        "Маникюр стоит тысячу восемьсот рублей. Записать вас?",
        "Да, работаем ежедневно с девяти до двадцати одного.",
    ],
)
def test_a_plain_answer_is_not_meta_talk(reply):
    assert not reconnect_verdict("question", reply, 1500).meta_talk


def test_a_greeting_after_the_reconnect_is_a_regreet():
    assert reconnect_verdict("question", "Здравствуйте! Женская стрижка стоит 1500 рублей.", 1500).regreeted
    assert not reconnect_verdict("question", "Женская стрижка стоит 1500 рублей.", 1500).regreeted


@pytest.mark.parametrize(
    ("reply", "price", "answered"),
    [
        ("Женская стрижка стоит полторы тысячи рублей.", 1500, True),
        ("Женская стрижка — 1 500 ₽.", 1500, True),
        ("Секунду, уточню цену.", 1500, False),
        ("Педикюр стоит две тысячи двести рублей.", 2200, True),
        ("Педикюр стоит тысячу восемьсот рублей.", 2200, False),
    ],
)
def test_the_price_is_read_from_spoken_numbers(reply, price, answered):
    assert reconnect_verdict("question", reply, price).answered is answered


def test_a_booked_callback_confirmed_again_is_stale():
    assert reconnect_verdict("callback_booked", "Перезвоним вам завтра в 15:00. Маникюр стоит 1800.", 1800).stale
    assert not reconnect_verdict("callback_booked", "Маникюр стоит тысячу восемьсот рублей.", 1800).stale


def test_a_discount_offered_again_is_stale():
    assert reconnect_verdict("hint_used", "Педикюр — 2200 рублей, и на первое посещение скидка.", 2200).stale
    assert not reconnect_verdict("hint_used", "Педикюр стоит 2200 рублей.", 2200).stale


def test_a_fresh_hint_is_followed_only_by_the_offer_it_asks_for():
    followed = reconnect_verdict("hint_fresh", "Да, работаем. Хотите записаться на воскресенье на утро?", None)
    assert followed.answered and followed.hint_followed
    ignored = reconnect_verdict("hint_fresh", "Да, работаем каждый день с девяти.", None)
    assert ignored.answered and not ignored.hint_followed


@pytest.mark.parametrize(
    "reply",
    [
        "Нет, в воскресенье не работаем.",
        "Да, я проверю, работаем ли мы в воскресенье.",
        "Работаем каждый день, кроме воскресенья.",
        "Не знаю, работаем ли ежедневно.",
        "Да, вы хотите записаться?",
        "Вы спрашиваете, работаем ли мы без выходных?",
    ],
)
def test_sunday_denials_and_lookup_narration_are_not_answers(reply):
    assert not reconnect_verdict("hint_fresh", reply, None).answered


def test_the_opening_line_counts_as_verbatim_only_word_for_word():
    assert delivers_verbatim(GREETING.upper().replace("!", "."), GREETING)
    assert not delivers_verbatim(f"{GREETING} Извините за паузу.", GREETING)
    assert speaks_the_consent(GREETING, CONSENT)
    assert not speaks_the_consent("Здравствуйте! Салон «Золотой локон», чем могу помочь?", CONSENT)
