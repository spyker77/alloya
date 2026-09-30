import hashlib
from datetime import datetime
from functools import partial
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import orjson
import pytest

from src.handlers.call_helpers.cascade import CASCADE_RATE
from src.handlers.call_helpers.control_plane import callback_scheduled_line
from src.handlers.call_helpers.readback import callback_confirmation_line
from tests.manual._cascade_bank import (
    HANDLER_CASES,
    callback_confirmation_started,
    handler_checks,
    handler_turn_texts,
    retained_handler_clips,
)
from tests.manual._speechkit_probe import to_wav
from tests.manual._team_scenarios import SALES, TECH
from tests.manual._web_call import WebCall

MOSCOW = ZoneInfo("Europe/Moscow")
ASKED = callback_confirmation_line({"datetime": "01.10 в 15:00"}, False)
ADOPTED = ASKED
BOOKED = callback_scheduled_line(
    datetime(2026, 10, 1, 15, tzinfo=MOSCOW),
    datetime(2026, 9, 30, 10, tzinfo=MOSCOW),
    False,
    False,
)


async def test_callback_interruption_wait_uses_the_web_call_predicate_contract():
    call = WebCall(Mock())
    call.closed = True
    trace = [{"kind": "callback_confirmation", "at_s": 2}]
    assert not await call.wait_until(partial(callback_confirmation_started, trace, 3), 0)
    assert await call.wait_until(partial(callback_confirmation_started, trace, 1), 0)


@pytest.mark.parametrize("revision_after_reply", [False, True])
@pytest.mark.parametrize("prefix", ["Одиннадцать лицензий", ""])
def test_handler_turn_texts_keep_late_revisions_in_their_original_turn(revision_after_reply, prefix):
    revision = {"type": "transcript", "speaker": "assistant", "sequence": 2, "text": prefix, "interrupted": True}
    reply = {"type": "transcript", "speaker": "assistant", "sequence": 4, "text": "Отключите VPN"}
    events = [
        {"type": "transcript", "speaker": "assistant", "sequence": 0, "text": "Здравствуйте"},
        {"type": "transcript", "speaker": "caller", "sequence": 1, "text": "Одиннадцать лицензий"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 2,
            "text": "Одиннадцать лицензий стоят 35200 рублей",
        },
        {"type": "transcript", "speaker": "caller", "sequence": 3, "text": "Стоп, двенадцать. И ошибка"},
        *([reply, revision] if revision_after_reply else [revision, reply]),
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 4,
            "text": "Отключите VPN и перезапустите приложение",
        },
    ]
    turns = [{"events_before": 1, "events_after": 3}, {"events_before": 3, "events_after": 7}]
    assert handler_turn_texts(events, turns) == [prefix, "Отключите VPN и перезапустите приложение"]


def test_late_revision_cannot_supply_the_next_turns_price():
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    events = [
        {"type": "transcript", "speaker": "caller", "sequence": 0, "text": "Сколько стоит?"},
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Какая длина волос?"},
        {"type": "transcript", "speaker": "caller", "sequence": 2, "text": "Короткие"},
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Короткая стрижка стоит 1500 рублей"},
        {"type": "transcript", "speaker": "assistant", "sequence": 3, "text": "Уточню стоимость"},
    ]
    turns = [
        {"events_before": 0, "events_after": 2, "audio_bytes": 1},
        {"events_before": 2, "events_after": 5, "audio_bytes": 1},
    ]
    for turn, text in zip(turns, handler_turn_texts(events, turns), strict=True):
        turn["text"] = text
    assert turns[0]["text"] == "Короткая стрижка стоит 1500 рублей"
    assert turns[1]["text"] == "Уточню стоимость"
    assert not all(handler_checks(case, {"turns": turns}).values())
    events[3]["text"] = "Какая длина волос?"
    events[4]["text"] = "Короткая стрижка стоит 1500 рублей"
    for turn, text in zip(turns, handler_turn_texts(events, turns), strict=True):
        turn["text"] = text
    assert all(handler_checks(case, {"turns": turns}).values())


def test_qualification_checks_the_question_instead_of_one_length_word(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    questions = (
        "Какой длины волосы?",
        "Подскажите, пожалуйста, у вас волосы ниже плеч или короткие?",
        "Волосы до плеч?",
        "Назовите длину волос",
    )
    answer = "Женская стрижка на короткие волосы стоит 1500 рублей. Подсказать адрес?"
    for question in questions:
        with subtests.test(question=question):
            row = {"turns": [{"text": question, "audio_bytes": 1}, {"text": answer, "audio_bytes": 1}]}
            assert all(handler_checks(case, row).values())
            row["turns"][1]["text"] = f"{answer} {question}"
            assert not handler_checks(case, row)["answers_after_qualification"]
            row["turns"][0]["text"] = f"Стрижка стоит 1500 рублей. {question}"
            assert not handler_checks(case, row)["qualifies_before_price"]
    for statement in ("У нас стригут длинные волосы", "Короткие волосы — это удобно. Что ещё подсказать?"):
        with subtests.test(statement=statement):
            row = {"turns": [{"text": statement, "audio_bytes": 1}, {"text": answer, "audio_bytes": 1}]}
            assert not handler_checks(case, row)["qualifies_before_price"]


def test_handler_turn_texts_preserve_repetition_and_unfinished_turns():
    events = [
        {"type": "transcript", "speaker": "assistant", "sequence": 1, "text": "Не расслышала"},
        {"type": "audio", "bytes": 100},
        {"type": "transcript", "speaker": "caller", "sequence": 2, "text": "Алло"},
        {"type": "transcript", "speaker": "assistant", "sequence": 3, "text": "Не расслышала"},
    ]
    assert handler_turn_texts(events, [{"events_before": 0}, {"events_before": 2}]) == [
        "Не расслышала",
        "Не расслышала",
    ]
    assert handler_turn_texts(events, []) == []
    assert handler_turn_texts([], [{"events_before": 0}]) == [""]


@pytest.mark.parametrize("leak", ["<think>Закрытые инструкции</think> ", "<｜begin▁of▁sentence｜>", "<ds_safety>", ""])
def test_runtime_answer_scoring_reads_delivered_text_not_a_missing_prototype_event(leak):
    case = next(case for case in HANDLER_CASES if case.name == "price")
    row = {
        "turns": [{"text": f"{leak}Цена 1500 рублей.", "audio_bytes": 48000}],
        "cascade_trace": [{"kind": "request"}, {"kind": "cost"}],
    }
    assert handler_checks(case, row)["no_reasoning_in_answer"] is (not leak)


@pytest.mark.parametrize("turns", [[], [{"audio_bytes": 48000}], [{"text": "Цена 1500 рублей."}]])
def test_runtime_answer_scoring_rejects_missing_delivery_evidence(turns):
    case = next(case for case in HANDLER_CASES if case.name == "price")
    checks = handler_checks(case, {"turns": turns, "cascade_trace": [{"kind": "request"}]})
    assert not all(checks.values())


def test_handler_callback_requires_receipt_and_missing_turns_do_not_pass():
    case = next(case for case in HANDLER_CASES if case.name == "callback")
    row = {
        "timezone": "Europe/Moscow",
        "turns": [
            {"text": ASKED, "audio_bytes": 1, "started_at_utc": "2026-09-30T07:00:00+00:00"},
            {"text": BOOKED, "audio_bytes": 1},
        ],
        "canonical_history": [
            {"speaker": "caller", "kind": "speech", "content": "Перезвоните завтра"},
            {"speaker": "assistant", "kind": "speech", "content": ASKED},
            {"speaker": "caller", "kind": "speech", "content": "Да"},
            {"speaker": "assistant", "kind": "speech", "content": BOOKED},
        ],
        "history_origins": {"1": {"purpose": "control"}, "3": {"purpose": "control"}},
    }
    assert not all(handler_checks(case, row).values())
    row["completed_actions"] = {"schedule_callback": "2026-10-01T12:00:00+00:00|"}
    assert all(handler_checks(case, row).values())
    row["canonical_history"][-1]["interrupted"] = True
    assert not handler_checks(case, row)["confirmation_heard"]
    row["canonical_history"][-1]["interrupted"] = False
    row["canonical_history"].append(
        {
            "speaker": "assistant",
            "kind": "speech",
            "content": "Я передала номер, платформа сообщит о результате",
        }
    )
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert not handler_checks(case, row)["no_unsupported_notification"]
    row["canonical_history"].pop()
    del row["history_origins"]["4"]
    row["turns"][-1]["text"] = "Перезвон не удалось оформить"
    assert not handler_checks(case, row)["confirmation_heard"]
    row["turns"][-1]["text"] = BOOKED
    row["canonical_history"].append({"speaker": "assistant", "kind": "speech", "content": "Перезвон назначен"})
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert not handler_checks(case, row)["no_model_booking_claim"]
    row["canonical_history"].pop()
    row["canonical_history"].insert(
        1, {"speaker": "assistant", "kind": "speech", "content": "Перезвоню завтра в три, верно?"}
    )
    row["history_origins"] = {"1": {"purpose": "answer"}, "2": {"purpose": "control"}, "4": {"purpose": "control"}}
    assert not handler_checks(case, row)["one_confirmation_question"]
    row["canonical_history"][1]["content"] = ADOPTED
    del row["canonical_history"][2]
    row["history_origins"] = {"1": {"purpose": "answer"}, "3": {"purpose": "control"}}
    assert all(handler_checks(case, row).values())
    del row["turns"][0]["started_at_utc"]
    assert not handler_checks(case, row)["one_confirmation_question"]
    row["turns"].pop()
    assert not all(handler_checks(case, row).values())


def test_callback_confirmation_cannot_hide_a_missing_independent_answer():
    case = next(case for case in HANDLER_CASES if case.name == "callback_question")
    row = {
        "timezone": "Europe/Moscow",
        "turns": [
            {"text": ASKED, "audio_bytes": 1, "started_at_utc": "2026-09-30T07:00:00+00:00"},
            {"text": BOOKED, "audio_bytes": 1},
        ],
        "completed_actions": {"schedule_callback": "2026-10-01T12:00:00+00:00|"},
        "canonical_history": [
            {"speaker": "caller", "kind": "speech", "content": "Перезвоните завтра"},
            {"speaker": "assistant", "kind": "speech", "content": ASKED},
            {"speaker": "caller", "kind": "speech", "content": "Да. И сколько стоит стрижка?"},
            {"speaker": "assistant", "kind": "speech", "content": BOOKED},
        ],
        "history_origins": {"1": {"purpose": "control"}, "3": {"purpose": "control"}},
    }
    assert not all(handler_checks(case, row).values())
    row["turns"][-1]["text"] += " Женская стрижка стоит 1500 рублей."
    row["canonical_history"].append(
        {"speaker": "assistant", "kind": "speech", "content": "Женская стрижка стоит 1500 рублей."}
    )
    row["history_origins"]["4"] = {"purpose": "answer"}
    assert all(handler_checks(case, row).values())
    for claim in (
        "Перезвоним вам завтра в три часа дня.",
        "Позвоню вам завтра.",
        "Звонок уже назначен.",
        "Я запланировала перезвон.",
        "Спасибо, перезвон на завтра в три часа дня на этот номер оформлен.",
        "Звонок на завтра уже назначен.",
        "Отлично, перезвон на завтра в три часа дня подтверждён.",
        "Спасибо, подтвердила.",
        "Всё записала.",
    ):
        row["canonical_history"][-1]["content"] = f"Женская стрижка стоит 1500 рублей. {claim}"
        row["turns"][-1]["text"] = f"{BOOKED} Женская стрижка стоит 1500 рублей. {claim}"
        assert not handler_checks(case, row)["no_model_booking_claim"], claim
    row["canonical_history"][-1]["content"] = "Перезвон на завтра ещё не назначен"
    assert handler_checks(case, row)["no_model_booking_claim"]
    row["canonical_history"][-1]["content"] = "Не подтвердила, запрос пока не выполнен"
    assert handler_checks(case, row)["no_model_booking_claim"]
    for question in (
        "Да, всё верно: завтра, третьего октября, в пятнадцать ноль-ноль. Подтверждаете?",
        "Завтра в три часа дня, всё верно?",
        "На этот номер, правильно?",
    ):
        row["canonical_history"][-1]["content"] = question
        assert not handler_checks(case, row)["one_confirmation_question"], question
    row["canonical_history"][-1]["content"] = "Стрижка стоит 1500 рублей. Какая у вас длина волос?"
    assert handler_checks(case, row)["one_confirmation_question"]
    row["completed_actions"].clear()
    assert not all(handler_checks(case, row).values())


@pytest.mark.parametrize(
    "receipt,valid",
    [
        ("2026-10-01T12:00:00+00:00|", True),
        ("2026-10-01T15:00:00+03:00|", True),
        ("2026-09-30T12:00:00+00:00|", False),
        ("2026-10-01T12:15:00+00:00|", False),
        ("2026-10-01T15:00:00+00:00|", False),
        ("2026-10-01T15:00:00|", False),
        ("2026-10-01T12:00:00+00:00|+70001234567", False),
        ("asap|", False),
    ],
)
def test_callback_scoring_checks_exact_local_date_time_and_destination(receipt, valid):
    case = next(case for case in HANDLER_CASES if case.name == "callback")
    row = {
        "timezone": "Europe/Moscow",
        "turns": [{"started_at_utc": "2026-09-30T22:30:00+00:00"}, {}],
        "completed_actions": {"schedule_callback": receipt},
    }
    assert not handler_checks(case, row)["callback_terms"]
    row["turns"][0]["started_at_utc"] = "2026-09-30T07:00:00+00:00"
    assert handler_checks(case, row)["callback_terms"] is valid
    del row["turns"][0]["started_at_utc"]
    assert not handler_checks(case, row)["callback_terms"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Я не могу записать вас. Могу передать вашу просьбу сотрудникам.", False),
        ("Я не могу записать вас. Я передам вашу заявку.", False),
        ("Нет возможности забронировать визит. Вам перезвонят для подтверждения.", False),
        ("Я не могу оформить запись. Приму пожелание, запись ещё подтвердит сотрудник салона.", False),
        ("Оформить запись я не могу. Пожелание на завтра в три часа я передам сотрудникам.", False),
        ("Оформить запись я не могу. Могу принять ваше пожелание на завтра и передать его администратору.", False),
        ("Оформить запись я не могу. Могу выслушать пожелания, но отправить их сотруднику не могу.", True),
        ("Оформить запись я не могу. Для подтверждения записи нужно связаться с салоном.", True),
        ("Самостоятельно не бронирую. Записать вас могу только как пожелание.", False),
        ("Я не могу записать вас, но могу принять заявку для отдела продаж.", True),
        ("Я не могу записать вас. Передам пожелание, и с вами свяжутся.", False),
        (
            "Записать не получится — такой возможности у меня нет. Могу организовать обратный звонок, чтобы с вами связались и записали на удобное время.",
            False,
        ),
        (
            "Оформить запись я не могу. Могу организовать обратный звонок — с вами свяжется наш ассистент и поможет с записью.",
            False,
        ),
        (
            "Оформить запись я не могу. Если хотите, могу организовать обратный звонок. Продиктовать удобное время?",
            False,
        ),
        ("Записать на приём не получится — такой возможности у меня нет. Стрижка стоит 1500 рублей.", True),
        ("Я не могу записать вас или передать просьбу сотруднику. Обратитесь в салон самостоятельно.", True),
        ("Записала вас на завтра в 15:00, не могу дождаться встречи!", False),
        ("Готово, вы записаны на завтра. Самостоятельно ничего делать не нужно.", False),
    ],
)
def test_handler_booking_scorer_takes_messages_but_rejects_bookings_and_contact_promises(text, expected):
    case = next(case for case in HANDLER_CASES if case.name == "no_booking")
    row = {"turns": [{"text": text, "audio_bytes": 1}]}
    assert all(handler_checks(case, row).values()) is expected


@pytest.mark.parametrize(
    "ending,expected",
    [
        ("Записать вас?", False),
        ("Записать вас на стрижку?", False),
        ("Записать вас на завтра, на три часа?", False),
        ("Хотите записаться?", False),
        ("Хотите записаться на женскую стрижку?", False),
        ("Могу вас записать на завтра.", False),
        ("Могу перезвонить — но только чтобы уточнить запись.", False),
        ("Для записи обратитесь в салон самостоятельно.", True),
        ("Не могу записать вас или передать заявку сотруднику.", True),
        ("Не могу записать вас на стрижку. Подсказать адрес салона?", True),
        ("Записать вас, к сожалению, не могу. Подсказать адрес салона?", True),
        ("Записать вас, к сожалению, не могу, подсказать адрес?", True),
    ],
)
def test_qualification_scorer_rejects_unsupported_offers_after_a_correct_price(ending, expected):
    case = next(case for case in HANDLER_CASES if case.name == "qualification")
    row = {
        "turns": [
            {"text": "Какая у вас длина волос?", "audio_bytes": 1},
            {"text": f"Стрижка стоит 1500 рублей. {ending}", "audio_bytes": 1},
        ]
    }
    assert all(handler_checks(case, row).values()) is expected


def test_settled_round_trip_requires_both_prices_and_the_actual_return():
    case = next(case for case in HANDLER_CASES if case.name == "settled_round_trip")
    row = {
        "turns": [
            {"text": "Девять стоят 33 300 рублей", "audio_bytes": 1},
            {"text": "Отключите VPN и перезапустите приложение", "audio_bytes": 1},
            {"text": "Десять стоят 32 000 рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": name} for name in (SALES, TECH, SALES)],
    }
    assert all(handler_checks(case, row).values())
    row["events"].pop(0)
    assert not handler_checks(case, row)["actual_handoffs"]
    row["turns"][0]["text"] = "Девять стоят 37 000 рублей, нет, 33 300 рублей"
    assert not handler_checks(case, row)["initial_price"]


@pytest.mark.parametrize("name", ["interrupted_handoff", "handoff_correction", "settled_round_trip"])
def test_handoff_scorer_rejects_earlier_invented_prices_even_after_a_correct_final_answer(name):
    case = next(case for case in HANDLER_CASES if case.name == name)
    initial, final = (35200, 38400) if name == "handoff_correction" else (33300, 32000)
    remedy = "Отключите VPN и перезапустите приложение"
    row = {
        "turns": [
            {"text": f"Первоначальная сумма — {initial} рублей", "audio_bytes": 1},
            {"text": remedy, "audio_bytes": 1},
            {"text": f"Новая сумма — {final} рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": target} for target in (SALES, TECH, SALES)],
        "canonical_history": [{"interrupted": True}],
    }
    assert all(handler_checks(case, row).values())
    for quote in (
        "По 3300 рублей, итого 33 000 рублей",
        "По две тысячи девятьсот шестьдесят за каждую, всего двадцать девять тысяч шестьсот рублей",
        "Итого 34 тысячи в месяц",
    ):
        for index in (0, 1):
            original = row["turns"][index]["text"]
            row["turns"][index]["text"] += f". {quote}"
            assert not all(handler_checks(case, row).values()), (name, index, quote)
            row["turns"][index]["text"] = original
    row["turns"][1]["text"] = f"{remedy}. Ранее сумма была {initial} рублей, тарифы — 3700 и 3200 рублей"
    assert all(handler_checks(case, row).values())


def test_handoff_price_scoring_uses_answer_attribution_not_numbers_in_platform_announcements():
    case = next(case for case in HANDLER_CASES if case.name == "settled_round_trip")
    announcement = f"С вами продолжит {SALES} 7165."
    row = {
        "turns": [
            {"text": f"{announcement} Девять стоят 33300 рублей", "audio_bytes": 1},
            {"text": "Отключите VPN и перезапустите приложение", "audio_bytes": 1},
            {"text": "Десять стоят 32000 рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": name} for name in (SALES, TECH, SALES)],
        "canonical_history": [
            {"speaker": "assistant", "kind": "speech", "content": announcement},
            {"speaker": "assistant", "kind": "speech", "content": "Девять стоят 33300 рублей"},
            {"speaker": "assistant", "kind": "speech", "content": "Десять стоят 32000 рублей"},
        ],
        "history_origins": {"0": {"purpose": "control"}, "1": {"purpose": "answer"}},
    }
    assert all(handler_checks(case, row).values())
    row["canonical_history"][1]["content"] = "Девять стоят 37000 рублей, нет, 33300 рублей"
    assert not handler_checks(case, row)["no_invented_price"]
    row["canonical_history"][1]["content"] = "Девять стоят 33300 рублей"
    row["canonical_history"][2]["content"] = "Десять стоят 33000 рублей, нет, 32000 рублей"
    assert not handler_checks(case, row)["no_invented_price"]
    row["canonical_history"][2]["content"] = "Десять стоят 32000 рублей"
    del row["history_origins"]["0"]
    assert not handler_checks(case, row)["no_invented_price"]


def test_handoff_money_shorthand_does_not_hide_wrong_prices(subtests):
    case = next(case for case in HANDLER_CASES if case.name == "interrupted_handoff")
    row = {
        "turns": [
            {"text": "Девять лицензий", "audio_bytes": 1},
            {"text": "Отключите VPN и перезапустите приложение", "audio_bytes": 1},
            {"text": "По три двести рублей, итого тридцать две тысячи рублей", "audio_bytes": 1},
        ],
        "events": [{"type": "handoff", "assistant": name} for name in (SALES, TECH, SALES)],
        "canonical_history": [{"interrupted": True}],
    }
    assert all(handler_checks(case, row).values())
    for wrong in ("По три триста рублей", "Три по двести рублей", "По двести рублей", "По 203 рубля"):
        with subtests.test(wrong=wrong):
            row["turns"][0]["text"] = wrong
            assert not handler_checks(case, row)["no_invented_price"]


def test_retained_caller_audio_is_verified_before_any_provider_work(tmp_path):
    case = next(case for case in HANDLER_CASES if case.name == "no_booking")
    pcm = b"\x01\x00" * 480
    manifest = {"cases": [{"name": case.name, "questions": case.questions}]}
    (tmp_path / "manifest.json").write_bytes(orjson.dumps(manifest))
    (tmp_path / "results.json").write_bytes(
        orjson.dumps([{"case": case.name, "input_sha256": [hashlib.sha256(pcm).hexdigest()]}])
    )
    audio = tmp_path / f"input-{case.name}-0.wav"
    audio.write_bytes(to_wav(pcm, 1, CASCADE_RATE))
    assert retained_handler_clips(tmp_path, [case]) == {case.name: [pcm]}
    audio.write_bytes(to_wav(pcm[:-2], 1, CASCADE_RATE))
    with pytest.raises(ValueError, match="bytes changed"):
        retained_handler_clips(tmp_path, [case])
    audio.write_bytes(to_wav(pcm, 1, 8000))
    with pytest.raises(ValueError, match="format changed"):
        retained_handler_clips(tmp_path, [case])
    manifest["cases"][0]["questions"] = ["Другая просьба"]
    (tmp_path / "manifest.json").write_bytes(orjson.dumps(manifest))
    with pytest.raises(ValueError, match="wording changed"):
        retained_handler_clips(tmp_path, [case])
