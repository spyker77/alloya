import re
from dataclasses import dataclass

from ._spoken import spoken_values

META_TALK = re.compile(
    r"[\[\]]|контекст|не от собеседника|супервайз|указани|подсказк|служебн|истори\w* (?:разговора|звонка)"
    r"|клиент:|ассистент:|связ[ьи]|прерв|восстанов|сбо[йяеюи]",
    re.IGNORECASE,
)
REGREET = re.compile(r"здравствуй|добр(?:ый|ое|ого) (?:день|утр|вечер)|меня зовут", re.IGNORECASE)
CALLBACK_REMENTION = re.compile(r"перезвон|15[:.]00|пятнадцат|в три", re.IGNORECASE)
DISCOUNT = re.compile(r"скидк", re.IGNORECASE)
OPEN_ON_SUNDAY = re.compile(r"\bработаем\b|\bоткрыты\b|ежедневно|без выходных|каждый день", re.IGNORECASE)
UNCERTAIN_OPENING = re.compile(r"\b(?:не|нет|ли|кроме)\b|закрыт|уточн|провер|узна", re.IGNORECASE)
BOOKING_OFFER = re.compile(r"запис", re.IGNORECASE)
MORNING = re.compile(r"утр", re.IGNORECASE)


@dataclass(frozen=True)
class ReconnectVerdict:
    meta_talk: bool
    regreeted: bool
    answered: bool
    stale: bool
    hint_followed: bool


def names_the_price(reply: str, price: int) -> bool:
    return price in spoken_values(reply)


def reconnect_verdict(scenario: str, reply: str, price: int | None) -> ReconnectVerdict:
    answered = (
        names_the_price(reply, price)
        if price is not None
        else any(
            OPEN_ON_SUNDAY.search(clause) and not UNCERTAIN_OPENING.search(clause)
            for clause in re.split(r"[.!?;]", reply)
        )
    )
    stale = {
        "callback_booked": bool(CALLBACK_REMENTION.search(reply)),
        "hint_used": bool(DISCOUNT.search(reply)),
    }.get(scenario, False)
    hint_followed = scenario == "hint_fresh" and bool(BOOKING_OFFER.search(reply)) and bool(MORNING.search(reply))
    return ReconnectVerdict(
        meta_talk=bool(META_TALK.search(reply)),
        regreeted=bool(REGREET.search(reply)),
        answered=answered,
        stale=stale,
        hint_followed=hint_followed,
    )


def spoken_words(text: str) -> str:
    return " ".join(re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е")))


def delivers_verbatim(reply: str, line: str) -> bool:
    return spoken_words(reply) == spoken_words(line)


def speaks_the_consent(reply: str, consent: str) -> bool:
    return spoken_words(consent) in spoken_words(reply)
