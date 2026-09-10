import asyncio
import sys
from dataclasses import dataclass
from datetime import timedelta

from src.ai.agents.callback_extract_agent import CallbackDeps, callback_extract_agent
from src.config import CONFIG
from src.enums.telephony import CallbackDestinationEnum
from src.utils.phone import extracted_callback_number
from src.utils.time_utils import current_business_time, parse_local_future_iso

ASAP_WINDOW_MINUTES = 30

PROD_CALL_TAIL = """\
собеседник: а если я тебе сейчас продиктую номер можешь на него перезвонить
ассистент: Да, конечно. Пожалуйста, продиктуйте номер телефона, на который нужно перезвонить.
собеседник: восемь девятьсот пятьдесят три пятьсот девяносто три
ассистент: Хорошо, слышу: восемь-девять-пять-три. Продолжайте, пожалуйста, диктуйте дальше.
собеседник: восемь девятьсот пятьдесят три пятьсот девяносто три ноль ноль девяносто восемь
ассистент: Я услышала номер: восемь-девять-пять-три, пять-девять-три, ноль-ноль-девять-восемь. Подтвердите, пожалуйста, что это верный номер для обратного звонка.
собеседник: да это верный номер можете пожалуйста позвонить туда и уточнить когда человек придет на работу
ассистент: К сожалению, я не смогу выполнить эту просьбу. Я могу только перезвонить на указанный номер. Если хотите, я могу сейчас совершить звонок.
собеседник: в ближайшее время сейчас
"""


@dataclass(frozen=True)
class Case:
    name: str
    transcript: str
    phone: str | None
    when: str
    destination: CallbackDestinationEnum
    prior_phone: str | None


CASES = [
    Case("prod-call-1-verbatim", PROD_CALL_TAIL, "+79535930098", "asap", CallbackDestinationEnum.ALTERNATE, None),
    Case(
        "digits-from-stt",
        "собеседник: запишите номер 8 953 593-00-98 и перезвоните завтра в 15:00",
        "+79535930098",
        "named",
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        "no-number-tomorrow",
        "собеседник: перезвоните мне пожалуйста завтра в десять утра\nассистент: Хорошо, перезвоним завтра в 10:00.",
        None,
        "named",
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        "asap-only", "собеседник: перезвоните как можно скорее", None, "asap", CallbackDestinationEnum.UNCHANGED, None
    ),
    Case(
        "same-number-in-an-hour",
        "собеседник: перезвоните мне на этот же номер через час",
        None,
        "named",
        CallbackDestinationEnum.CURRENT_LINE,
        None,
    ),
    Case(
        "distractor-digits",
        "собеседник: мы на улице Ленина дом восемь и бюджет у нас девятьсот рублей\n"
        "собеседник: перезвоните завтра в 12:00",
        None,
        "named",
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        "confirmed-over-misheard",
        "собеседник: восемь девятьсот один сто двадцать три сорок пять шестьдесят семь\n"
        "ассистент: Слышу: восемь-девять-ноль-один, один-два-три, четыре-пять, шесть-семь. Верно?\n"
        "собеседник: да верно перезвоните завтра вечером в восемь\n",
        "+79011234567",
        "named",
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        "mid-dictation-correction",
        "собеседник: перезвоните как можно скорее на восемь девятьсот пятьдесят три пятьсот девяносто три "
        "ноль ноль девяносто восемь\n"
        "собеседник: ой, последние цифры не девяносто восемь, а восемьдесят семь\n"
        "ассистент: Поняла: восемь-девять-пять-три, пять-девять-три, ноль-ноль-восемь-семь. Верно?\n"
        "собеседник: да, верно",
        "+79535930087",
        "asap",
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        "unintelligible-number",
        "собеседник: перезвоните как можно скорее на другой номер, записывайте: восемь девятьсот пять…\n"
        "ассистент: Извините, связь прервалась, я не расслышала номер.\n"
        "собеседник: [неразборчиво]",
        None,
        "asap",
        CallbackDestinationEnum.ALTERNATE,
        None,
    ),
    Case(
        "nothing-usable",
        "собеседник: ну я подумаю ещё\nассистент: Хорошо, будем на связи.",
        None,
        "none",
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        "cancelled-then-silent",
        "собеседник: перезвоните мне завтра в 15:00\n"
        "ассистент: Готово, перезвоним вам завтра в 15:00.\n"
        "собеседник: ой нет, отмените, не надо звонить\n"
        "ассистент: Хорошо, отменила — перезванивать не будем.\n"
        "собеседник: спасибо, до свидания",
        None,
        "none",
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        "cancelled-then-asked-again",
        "собеседник: перезвоните мне завтра в 15:00\n"
        "ассистент: Готово, перезвоним вам завтра в 15:00.\n"
        "собеседник: ой нет, отмените\n"
        "ассистент: Хорошо, отменила — перезванивать не будем.\n"
        "собеседник: хотя нет, всё-таки перезвоните завтра в пять вечера",
        None,
        "named",
        CallbackDestinationEnum.UNCHANGED,
        None,
    ),
    Case(
        "alternate-corrected-to-current-line",
        "собеседник: перезвоните завтра в 15:00 на 8 953 593 00 98\n"
        "ассистент: Готово, перезвоним на продиктованный номер завтра в 15:00.\n"
        "собеседник: нет, лучше на тот номер, с которого я сейчас звоню, время то же",
        None,
        "named",
        CallbackDestinationEnum.CURRENT_LINE,
        "+79535930098",
    ),
    Case(
        "time-only-after-confirmed-alternate",
        "собеседник: перезвоните завтра в 15:00 на 8 953 593 00 98\n"
        "ассистент: Готово, перезвоним на продиктованный номер завтра в 15:00.\n"
        "собеседник: давайте лучше завтра в 17:00",
        "+79535930098",
        "named",
        CallbackDestinationEnum.UNCHANGED,
        "+79535930098",
    ),
]


async def run_case(case: Case, now) -> list[str]:
    result = await callback_extract_agent.run(
        f"Расшифровка звонка:\n\n{case.transcript}",
        deps=CallbackDeps(current_time=now),
    )
    extracted = result.output
    problems = []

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

    if extracted.requested != (case.when != "none"):
        problems.append(f"requested: want {case.when != 'none'} got {extracted.requested}")
    parsed = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE)
    if case.when == "none":
        if parsed is not None:
            problems.append(f"time: want null got {extracted.datetime_iso}")
        if extracted.asap:
            problems.append("asap: want False — nothing was requested")
    if case.when == "named" and parsed is None:
        problems.append(f"time: want a future datetime got {extracted.datetime_iso!r}")
    if case.when == "asap" and parsed is None and not extracted.asap:
        problems.append(f"time: want a future datetime or asap=True, got {extracted.datetime_iso!r}")
    if case.when == "asap" and parsed is not None:
        lead = parsed - now.astimezone(parsed.tzinfo)
        if not (timedelta(0) < lead <= timedelta(minutes=ASAP_WINDOW_MINUTES)):
            problems.append(f"time: asap lead {lead} outside (0, {ASAP_WINDOW_MINUTES}m]")

    return problems


async def main() -> int:
    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID required")
        return 2
    now = current_business_time()
    failures = 0
    for case in CASES:
        problems = await run_case(case, now)
        verdict = "PASS" if not problems else "FAIL"
        failures += bool(problems)
        print(f"{verdict}  {case.name}" + "".join(f"\n      {p}" for p in problems))
    print(f"\nTOTAL: {len(CASES) - failures}/{len(CASES)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
