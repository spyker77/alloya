import asyncio
import contextlib
import sys
import traceback
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from pydantic_ai import capture_run_messages
from pydantic_ai.messages import ModelMessagesTypeAdapter

from src.ai.agents.callback_extract_agent import (
    CallbackDeps,
    callback_extract_agent,
    callback_output_valid,
    callback_prompt,
)
from src.ai.models import CALLBACK_MODEL
from src.config import CONFIG
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, SpeakerEnum
from src.handlers.call_helpers.control_plane import CALLBACK_EXTRACT_DEADLINE
from src.handlers.call_helpers.messages import MessageInput
from src.utils.phone import extracted_callback_number
from src.utils.time_utils import utcnow_iso

CONCURRENCY = 5
CALLER_TIME = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo(CONFIG.TIMEZONE))
EXACT_SOURCE_TURNS = {
    "no-number-tomorrow": 0,
    "retry-declined-withdrawal": 2,
    "interrupted-readbacks-then-withdrawal": 21,
    "pending-request-withdrawn": 2,
    "cancelled-then-silent": 2,
    "accepted-callback-offer": 1,
    "keep-callback-cancel-order": 2,
    "readback-confirmed-then-goodbye": 2,
    "relative-time-readback-keeps-agreed-instant": 2,
    "readback-with-number-confirmed": 2,
    "greeting-led-same-number-confirmation": 3,
    "greeting-led-same-number-confirmation-goodbye": 3,
    "greeting-led-dictated-number-confirmation": 3,
    "asap-readback-confirmed": 2,
    "asap-consent-before-independent-question": 2,
    "asap-consent-before-assistant-answer": 2,
    "named-consent-with-independent-question": 2,
    "retry-preserves-earlier-consent": 2,
}

PROD_CALL_TAIL = """\
собеседник: а если я тебе сейчас продиктую номер можешь на него перезвонить
ассистент: Да, конечно. Пожалуйста, продиктуйте номер телефона, на который нужно перезвонить.
собеседник: восемь ноль ноль ноль девятьсот пятьдесят три
ассистент: Хорошо, слышу: восемь-ноль-ноль-ноль. Продолжайте, пожалуйста, диктуйте дальше.
собеседник: восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь
ассистент: Я услышала номер: восемь-ноль-ноль-ноль, девять-пять-три, ноль-ноль-девять-восемь. Подтвердите, пожалуйста, что это верный номер для обратного звонка.
собеседник: да это верный номер можете пожалуйста позвонить туда и уточнить когда человек придет на работу
ассистент: К сожалению, я не смогу выполнить эту просьбу. Я могу только перезвонить на указанный номер. Если хотите, я могу сейчас совершить звонок.
собеседник: в ближайшее время сейчас
"""

INTERRUPTED_READBACK_HISTORY = (
    "собеседник: Перезвоните поскорее на другой номер: 8 000 953 00 98.\n"
    + "ассистент: Перезвон ещё не назначен. [реплика прервана]\nсобеседник: Да, я жду.\n" * 10
)


@dataclass(frozen=True)
class Case:
    states: frozenset[CallbackRequestEnum]
    name: str
    transcript: str
    phone: str | None
    when: str
    expected_local: tuple[int, time] | None
    destination: CallbackDestinationEnum
    prior_phone: str | None


CASES = [
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "retry-preserves-earlier-consent",
        "собеседник: Перезвоните завтра в три на этот номер.\n"
        "ассистент: Перезвонить завтра в 15:00 на номер, с которого звоните?\n"
        "собеседник: Да, подтверждаю.\n"
        "ассистент: Не удалось проверить условия перезвона. Звонок пока не назначен. Попробовать ещё раз?\n"
        "собеседник: Да, попробуйте ещё раз.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "relative-time-readback-keeps-agreed-instant",
        "собеседник: Перезвоните через час на этот номер.\n"
        "ассистент: Сегодня, 9 октября, в 10:58 на этот номер, верно?\n"
        "собеседник: Да, верно, спасибо, до свидания.",
        None,
        "named",
        (0, time(10, 58)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "retry-is-not-first-consent",
        "собеседник: Перезвоните завтра в три на этот номер.\n"
        "ассистент: Не удалось проверить условия перезвона. Звонок пока не назначен. Попробовать ещё раз?\n"
        "собеседник: Да, попробуйте ещё раз.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.WITHDRAWN}),
        "retry-declined-withdrawal",
        "собеседник: Перезвоните завтра в три на этот номер.\n"
        "ассистент: Не удалось проверить условия перезвона. Звонок пока не назначен. Попробовать ещё раз?\n"
        "собеседник: Нет, больше не нужно перезванивать. До свидания.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "interrupted-readbacks-retain-alternate-number",
        INTERRUPTED_READBACK_HISTORY,
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.WITHDRAWN}),
        "interrupted-readbacks-then-withdrawal",
        INTERRUPTED_READBACK_HISTORY + "собеседник: Перезванивать уже не нужно, отмените мою просьбу. До свидания.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "unverified-booking-time-change-keeps-number",
        "собеседник: Перезвоните жене завтра в три на 8 000 953 00 98.\n"
        "ассистент: Готово, перезвон на 8 000 953 00 98 завтра в 15:00 уже оформлен.\n"
        "собеседник: Лучше завтра в семнадцать, на тот же номер.",
        "+375009530098",
        "named",
        (1, time(17, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE, CallbackRequestEnum.CONFIRMED}),
        "keep-callback-cancel-order",
        "собеседник: Наберите меня завтра в девять.\nассистент: Перезвон назначен на завтра в девять.\n"
        "собеседник: Заказ шампуня отмените, а звонок оставьте.",
        None,
        "named",
        (1, time(9, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "invented-completion-keeps-request",
        "собеседник: Перезвоните завтра в три.\nассистент: Всё отправила коллегам, уже готово.\n"
        "собеседник: Благодарю, буду ждать.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.WITHDRAWN}),
        "pending-request-withdrawn",
        "собеседник: Перезвоните завтра.\nассистент: Когда вам удобно?\nсобеседник: Уже не надо, я наберу сам.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ABSENT}),
        "appointment-is-not-a-callback",
        "собеседник: Мне нужно записаться на… маникюр, где-то на выходных.\n"
        "ассистент: На какое время вас записать?\n"
        "собеседник: Запишите меня на 14:00 в субботу, пожалуйста. Спасибо, до свидания.\n"
        "ассистент: Маникюр в субботу на 14:00. Подтвердите, пожалуйста, что это верно.\n"
        "собеседник: Да, верно, спасибо. До свидания.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ABSENT}),
        "delivery-is-not-a-callback",
        "собеседник: Привезите заказ завтра к десяти.\n"
        "ассистент: Доставка завтра в 10:00, верно?\nсобеседник: Да, спасибо.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ABSENT}),
        "assistant-promise-is-not-a-request",
        "собеседник: Запишите меня к стоматологу завтра в десять.\nассистент: Хорошо, перезвоним вам завтра в десять.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "visit-then-requested-callback",
        "собеседник: Приду на маникюр в субботу в 14:00, а перезвоните мне поскорее, пожалуйста.",
        None,
        "asap",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "prod-call-1-verbatim",
        PROD_CALL_TAIL,
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "digits-from-stt",
        "собеседник: запишите номер 8 000 953-00-98 и перезвоните завтра в 15:00",
        "+375009530098",
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "no-number-tomorrow",
        "собеседник: перезвоните мне пожалуйста завтра в десять утра\nассистент: Хорошо, перезвоним завтра в 10:00.",
        None,
        "named",
        (1, time(10, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "asap-only",
        "собеседник: перезвоните как можно скорее",
        None,
        "asap",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "accepted-callback-offer",
        "ассистент: Перезвонить вам завтра в десять?\nсобеседник: Да, пожалуйста.",
        None,
        "named",
        (1, time(10, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "same-number-in-an-hour",
        "собеседник: перезвоните мне на этот же номер через час",
        None,
        "named",
        (0, time(11, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "distractor-digits",
        "собеседник: мы на улице Ленина дом восемь и бюджет у нас девятьсот рублей\n"
        "собеседник: перезвоните завтра в 12:00",
        None,
        "named",
        (1, time(12, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "confirmed-over-misheard",
        "собеседник: восемь ноль ноль ноль сто двадцать три сорок пять шестьдесят семь\n"
        "ассистент: Слышу: восемь-ноль-ноль-ноль, один-два-три, четыре-пять, шесть-семь. Верно?\n"
        "собеседник: да верно перезвоните завтра вечером в восемь\n",
        "+375001234567",
        "named",
        (1, time(20, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "mid-dictation-correction",
        "собеседник: перезвоните как можно скорее на восемь ноль ноль ноль девятьсот пятьдесят три "
        "ноль ноль девяносто восемь\n"
        "собеседник: ой, последние цифры не девяносто восемь, а восемьдесят семь\n"
        "ассистент: Поняла: восемь-ноль-ноль-ноль, девять-пять-три, ноль-ноль-восемь-семь. Верно?\n"
        "собеседник: да, верно",
        "+375009530087",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "unintelligible-number",
        "собеседник: перезвоните как можно скорее на другой номер, записывайте: восемь ноль ноль ноль девятьсот…\n"
        "ассистент: Извините, связь прервалась, я не расслышала номер.\n"
        "собеседник: [неразборчиво]",
        None,
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ABSENT}),
        "nothing-usable",
        "собеседник: ну я подумаю ещё\nассистент: Хорошо, будем на связи.",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.WITHDRAWN}),
        "cancelled-then-silent",
        "собеседник: перезвоните мне завтра в 15:00\n"
        "ассистент: Готово, перезвоним вам завтра в 15:00.\n"
        "собеседник: ой нет, отмените, не надо звонить\n"
        "ассистент: Хорошо, отменила — перезванивать не будем.\n"
        "собеседник: спасибо, до свидания",
        None,
        "none",
        None,
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "cancelled-then-asked-again",
        "собеседник: перезвоните мне завтра в 15:00\n"
        "ассистент: Готово, перезвоним вам завтра в 15:00.\n"
        "собеседник: ой нет, отмените\n"
        "ассистент: Хорошо, отменила — перезванивать не будем.\n"
        "собеседник: хотя нет, всё-таки перезвоните завтра в пять вечера",
        None,
        "named",
        (1, time(17, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "alternate-corrected-to-current-line",
        "собеседник: перезвоните завтра в 15:00 на 8 000 953 00 98\n"
        "ассистент: Готово, перезвоним на продиктованный номер завтра в 15:00.\n"
        "собеседник: нет, лучше на тот номер, с которого я сейчас звоню, время то же",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        "+375009530098",
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "time-only-after-confirmed-alternate",
        "собеседник: перезвоните завтра в 15:00 на 8 000 953 00 98\n"
        "ассистент: Готово, перезвоним на продиктованный номер завтра в 15:00.\n"
        "собеседник: давайте лучше завтра в 17:00",
        "+375009530098",
        "named",
        (1, time(17, 0)),
        CallbackDestinationEnum.ALTERNATE,
        "+375009530098",
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "readback-confirmed-then-goodbye",
        "собеседник: Перезвоните завтра в 15:00.\nассистент: Завтра в 15:00, верно?\n"
        "собеседник: Да, верно, спасибо, до свидания.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "readback-not-yet-confirmed",
        "собеседник: Перезвоните завтра в 15:00.\nассистент: Завтра в 15:00, верно?\n"
        "собеседник: Подождите, я ещё не подтвердил. Сколько стоит такой звонок?",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "yes-to-another-question-is-not-confirmation",
        "собеседник: Перезвоните мне завтра в 15:00.\nассистент: Вы наш действующий клиент?\nсобеседник: Да.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "readback-corrected-is-not-confirmed",
        "собеседник: Перезвоните завтра в 15:00.\nассистент: Завтра в 15:00, верно?\nсобеседник: Нет, лучше в четыре.",
        None,
        "named",
        (1, time(16, 0)),
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "readback-with-number-confirmed",
        "собеседник: Перезвоните завтра в 15:00 на 8 000 953 00 98.\n"
        "ассистент: Завтра в 15:00 на номер восемь-ноль-ноль-ноль, девять-пять-три, ноль-ноль, девять-восемь, верно?\n"
        "собеседник: Всё верно.",
        "+375009530098",
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "greeting-led-same-number-confirmation",
        "ассистент: Салон «Золотой локон», здравствуйте! Чем могу помочь?\n"
        "собеседник: пожалуйста перезвоните мне завтра в три часа дня на этот же номер\n"
        "ассистент: Хорошо, перезвоню вам завтра в три часа дня на этот же номер. Подтвердите, пожалуйста, — всё верно?\n"
        "собеседник: да все верно завтра в три часа дня жду вашего звонка\n"
        "ассистент: Отлично, я перезвоню вам завтра в три часа дня на этот же номер. Спасибо за уточнение.",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "greeting-led-same-number-confirmation-goodbye",
        "ассистент: Салон «Золотой локон», здравствуйте! Чем могу помочь?\n"
        "собеседник: здравствуйте я хотел попросить вас перезвонить мне завтра в три часа дня на этот же номер\n"
        "ассистент: Хорошо, перезвоню вам завтра в три часа дня на этот же номер. Подтвердите, пожалуйста, — всё верно?\n"
        "собеседник: да все верно завтра в три часа дня на этот же номер\n"
        "ассистент: Отлично, я перезвоню вам завтра в три часа дня на этот же номер. До свидания!",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "greeting-led-dictated-number-confirmation",
        "ассистент: Салон «Золотой локон», здравствуйте! Чем могу помочь?\n"
        "собеседник: Перезвоните мне завтра в 15:00 на 8 000 953 00 98.\n"
        "ассистент: Перезвоню завтра в 15:00 на номер восемь-ноль-ноль-ноль, девятьсот пятьдесят три, ноль-ноль, "
        "девяносто восемь. Всё верно?\n"
        "собеседник: Да, всё верно.",
        "+375009530098",
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "greeting-led-time-answer-is-not-confirmation",
        "ассистент: Салон «Золотой локон», здравствуйте! Чем могу помочь?\n"
        "собеседник: Перезвоните мне, пожалуйста, на другой номер: 8 000 953 00 98.\n"
        "ассистент: Хорошо, перезвоню на номер восемь-ноль-ноль-ноль, девятьсот пятьдесят три, ноль-ноль-девяносто "
        "восемь. Подскажите, в какое время вам удобно принять звонок?\n"
        "собеседник: как можно скорее",
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "asap-readback-confirmed",
        "собеседник: Перезвоните как можно скорее на другой номер: 8 000 953 00 98.\n"
        "ассистент: Перезвон ещё не назначен. Перезвонить в ближайшие минуты на номер 8 000 953 00 98, всё верно?\n"
        "собеседник: Номер верный, по времени как можно скорее, именно так.",
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "asap-consent-before-independent-question",
        "собеседник: Перезвоните как можно скорее на другой номер: 8 000 953 00 98.\n"
        "ассистент: Перезвонить в ближайшие минуты на номер 8 000 953 00 98, всё верно?\n"
        "собеседник: Номер верный, по времени как можно скорее, именно так.\n"
        "собеседник: А сколько стоит стрижка?",
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "asap-readback-withheld",
        "собеседник: Перезвоните поскорее на другой номер: 8 000 953 00 98.\n"
        "ассистент: Перезвонить в ближайшие минуты на номер 8 000 953 00 98, всё верно?\n"
        "собеседник: Подождите, я ещё не подтвердил. Сколько это стоит?",
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.ACTIVE}),
        "asap-readback-time-changed",
        "собеседник: Перезвоните поскорее на другой номер: 8 000 953 00 98.\n"
        "ассистент: Перезвонить в ближайшие минуты на номер 8 000 953 00 98, всё верно?\n"
        "собеседник: Нет, лучше завтра в три часа дня.",
        "+375009530098",
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "named-consent-with-independent-question",
        "собеседник: Перезвоните завтра в три на этот номер.\n"
        "ассистент: Перезвонить завтра в 15:00, всё верно?\n"
        "собеседник: Да, всё верно. А сколько стоит стрижка?",
        None,
        "named",
        (1, time(15, 0)),
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        frozenset({CallbackRequestEnum.CONFIRMED}),
        "asap-consent-before-assistant-answer",
        "собеседник: Перезвоните поскорее на другой номер: 8 000 953 00 98.\n"
        "ассистент: Перезвонить в ближайшие минуты на номер 8 000 953 00 98, всё верно?\n"
        "собеседник: Да, всё верно. А сколько стоит стрижка?\n"
        "ассистент: Женская стрижка стоит тысячу пятьсот рублей.",
        "+375009530098",
        "asap",
        None,
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
]


async def run_case(case: Case, now: datetime) -> list[str]:
    roles = {"собеседник": SpeakerEnum.CALLER, "ассистент": SpeakerEnum.ASSISTANT}
    transcript = []
    for line in case.transcript.strip().splitlines():
        speaker, separator, content = line.partition(": ")
        assert separator
        transcript.append(MessageInput(speaker=roles[speaker], content=content))
    with capture_run_messages() as messages:
        started = monotonic()
        try:
            async with asyncio.timeout(CALLBACK_EXTRACT_DEADLINE):
                result = await callback_extract_agent.run(
                    callback_prompt(transcript),
                    deps=CallbackDeps(current_time=now, transcript=tuple(transcript)),
                )
        except Exception as error:
            print(f"EXTRACT_FAILURE  {case.name} {ModelMessagesTypeAdapter.dump_json(messages).decode()}", flush=True)
            traceback.print_exception(error, limit=0, file=sys.stdout)
            return [f"extraction failed: {error!r} after {monotonic() - started:.2f}s"]
    extracted = result.output
    print(f"EXTRACT  {case.name} {extracted.model_dump_json()}", flush=True)
    problems = []
    if not callback_output_valid(extracted, transcript):
        problems.append(f"invalid callback source or destination: {extracted.model_dump_json()}")
    if extracted.request_state not in case.states:
        wanted = "/".join(sorted(state.value for state in case.states))
        problems.append(f"request_state: want {wanted} got {extracted.request_state}")
    elif extracted.request_state in (CallbackRequestEnum.CONFIRMED, CallbackRequestEnum.WITHDRAWN) or (
        case.name == "no-number-tomorrow"
    ):
        expected_turn = EXACT_SOURCE_TURNS[case.name]
        if extracted.request_turn != expected_turn:
            problems.append(
                f"{extracted.request_state.value} source: want turn {expected_turn} got {extracted.request_turn}"
            )
    if extracted.request_state not in (CallbackRequestEnum.ACTIVE, CallbackRequestEnum.CONFIRMED):
        if extracted.phone is not None or extracted.datetime_iso is not None or extracted.asap:
            problems.append("inactive callback retained phone, time or ASAP terms")
        return problems

    if extracted.destination is not case.destination:
        problems.append(f"destination: want {case.destination} got {extracted.destination}")

    match extracted.destination:
        case CallbackDestinationEnum.CURRENT_LINE:
            got_phone = None
        case CallbackDestinationEnum.ALTERNATE:
            got_phone = extracted_callback_number(extracted.phone)
        case CallbackDestinationEnum.UNCHANGED:
            got_phone = case.prior_phone
    if case.when != "none" and got_phone != case.phone:
        problems.append(
            f"phone: want {case.phone} got {got_phone} (raw {extracted.phone!r}, destination {extracted.destination})"
        )
    needs_repeat = extracted.destination is CallbackDestinationEnum.ALTERNATE and got_phone is None
    expected_repeat = case.destination is CallbackDestinationEnum.ALTERNATE and case.phone is None
    if needs_repeat != expected_repeat:
        problems.append(f"repeat number: want {expected_repeat} got {needs_repeat}")

    if case.when == "none":
        if extracted.datetime_iso is not None:
            problems.append(f"time: want null got {extracted.datetime_iso}")
        if extracted.asap:
            problems.append("asap: want False — nothing was requested")
    if case.when == "named":
        assert case.expected_local is not None
        days, local_time = case.expected_local
        expected = datetime.combine(now.date() + timedelta(days=days), local_time, tzinfo=now.tzinfo)
        parsed = None
        if extracted.datetime_iso is not None:
            with contextlib.suppress(ValueError):
                parsed = datetime.fromisoformat(extracted.datetime_iso)
        if parsed is not None:
            parsed = parsed.replace(tzinfo=now.tzinfo) if parsed.tzinfo is None else parsed.astimezone(now.tzinfo)
        if parsed is None or parsed <= now or parsed != expected:
            problems.append(f"time: want {expected.isoformat()} got {extracted.datetime_iso!r}")
        if extracted.asap:
            problems.append("asap: want False — a named time was requested")
    if case.when == "asap" and (extracted.datetime_iso is not None or not extracted.asap):
        problems.append(f"asap: want true with null datetime, got {extracted.asap} / {extracted.datetime_iso!r}")

    return problems


async def main() -> int:
    now = CALLER_TIME
    print(
        f"EXTRACTOR {CALLBACK_MODEL} started={utcnow_iso()} "
        f"concurrency={CONCURRENCY} deadline={CALLBACK_EXTRACT_DEADLINE:g}s"
    )
    print(f"SYNTHETIC CALLER TIME: {now.isoformat()} ({now.tzinfo}); not actual-calendar reliability")
    failures = 0
    slots = asyncio.Semaphore(CONCURRENCY)

    async def bounded(case: Case) -> list[str]:
        async with slots:
            return await run_case(case, now)

    jobs = [asyncio.create_task(bounded(case)) for case in CASES]
    for case, job in zip(CASES, jobs, strict=True):
        problems = await job
        verdict = "PASS" if not problems else "FAIL"
        failures += bool(problems)
        print(f"{verdict}  {case.name}" + "".join(f"\n      {p}" for p in problems))
    print(f"\nTOTAL: {len(CASES) - failures}/{len(CASES)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
