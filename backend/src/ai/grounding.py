import re
from itertools import groupby

from src.handlers.call_helpers.readback import spoken_tokens
from src.utils.phone import CALLBACK_NUMBER_SHAPES


def comparable(text: str) -> str:
    return " ".join(spoken_tokens(text.replace("ё", "е")))


def said_in_one_turn(value: str, turns: list[str]) -> bool:
    wanted = comparable(value)
    if not wanted:
        return False
    return any(f" {wanted} " in f" {comparable(turn)} " for turn in turns)


def spoken_digits(text: str) -> str:
    return "".join(ch for ch in comparable(text) if ch.isdigit())


def national_digits(value: str) -> str:
    digits = spoken_digits(value)
    for prefix, length in CALLBACK_NUMBER_SHAPES:
        if digits.startswith(prefix) and len(digits) == length:
            return digits[len(prefix) :]
    return ""


def digits_the_caller_said(value: str, turns: list[str]) -> bool:
    wanted = national_digits(value)
    if not wanted:
        return False
    canonical = spoken_digits(value)
    country = canonical[: -len(wanted)]
    trunk = {"7": "8", "375": "80"}[country]
    forms = {wanted, canonical, f"00{canonical}", f"{trunk}{wanted}"}
    limit = max(map(len, forms))
    for stop in range(1, len(turns) + 1):
        for start in range(stop - 1, max(-1, stop - limit - 1), -1):
            text = " ".join(turns[start:stop])
            partials: set[str] = set()
            corrections: set[tuple[str, str]] = set()
            previous = ""
            for numeric, tokens in groupby(spoken_tokens(text.replace("ё", "е")), str.isdecimal):
                if not numeric:
                    continue
                digits = "".join(tokens)
                if (previous, digits) in corrections:
                    return True
                partials = {part + digits for part in partials | {""} if len(part) + len(digits) <= limit}
                if partials & forms:
                    return True
                for part in partials:
                    for form in forms:
                        if len(part) != len(form):
                            continue
                        for size in range(1, len(wanted)):
                            if part[:-size] == form[:-size]:
                                corrections.add((part[-size:], form[-size:]))
                previous = digits
    return False


ACTION_CLAIM_PATTERNS = (
    r"оформ(?:лю|ляю|ляем|им|ит|ил|ила|или|лен|лена|лено|лены)",
    r"запи(?:шу|шем|шет|шут|сал|сала|сали|сан|сана|сано|саны|сываю|сываем)",
    r"отправ(?:лю|им|ит|ят|ил|ила|или|лен|лена|лено|лены|ляю|ляем)",
    r"пришл(?:ю|ем|ет|ют)",
    r"присла(?:л|ла|ли|н|на|но|ны)",
    r"переда(?:м|дим|ст|дут|л|ла|ли|ю|ем|н|на|но|ны)",
    r"перезвон(?:ю|им|ит|ят|ил|ила|или)",
    r"свяж(?:усь|емся|ется|утся)",
    r"связал(?:ся|ась|ись)",
    r"сообщ(?:у|им|ит|ат|ил|ила|или)",
    r"напомн(?:ю|им|ит|ят|ил|ила|или)",
    r"отмен(?:ю|им|ит|ят|ил|ила|или|ен|ена|ено|ены|яю|яем)",
    r"измен(?:ю|им|ит|ят|ил|ила|или|ен|ена|ено|ены|яю|яем)",
    r"продл(?:ю|им|ит|ят|ил|ила|или|ен|ена|ено|ены|еваю|еваем)",
    r"заброниру(?:ю|ем|ет|ют)",
    r"забронирова(?:л|ла|ли|н|на|но|ны)",
    r"брониру(?:ю|ем)",
    r"провед(?:у|ем|ет|ут|ен|ена|ено|ены)",
    r"провел(?:а|и)?",
    r"верн(?:у|ем|ет|ут|ул|ула|ули)",
    r"вернутся",
    r"возвращ(?:у|аем|ает|ают)",
    r"возвращен[аоы]?",
    r"сдела(?:ю|ем|ет|ют|л|ла|ли|н|на|но|ны)",
    r"реш(?:у|им|ит|ат|ил|ила|или|ен|ена|ено|ены)",
    r"примен(?:ю|им|ит|ят|ил|ила|или|ен|ена|ено|ены)",
    r"созда(?:м|дим|ст|дут|л|ла|ли|н|на|но|ны|ю|ем)",
    r"поставл(?:ю|ен|ена|ено|ены)",
    r"постави(?:м|т|л|ла|ли)",
    r"перевед(?:у|ем|ет|ут|ен|ена|ено|ены)",
    r"перевел(?:а|и)?",
    r"перевожу",
    r"соединя(?:ю|ем)",
    r"соедин(?:ю|им|ит|ят|ил|ила|или)",
    r"принят[аоы]?",
    r"прин(?:ял|яла|яли)",
    r"зарегистриру(?:ю|ем|ет|ют)",
    r"зарегистрирова(?:л|ла|ли|н|на|но|ны)",
    r"достав(?:лю|им|ит|ят|ил|ила|или|лен|лена|лено|лены)",
    r"выед(?:у|ем|ет|ут)",
    r"приед(?:у|ем|ет|ут)",
    r"прид(?:у|ем|ет|ут)",
    r"займ(?:усь|емся|ется|утся)",
    r"занима(?:юсь|емся|ется|ются)",
    r"провер(?:ю|им|ит|ят|ил|ила|или|ен|ена|ено|ены)",
    r"подтвержд(?:у|аю|ен|ена|ено|ены)",
    r"подтверди(?:л|ла|ли|м|т)",
    r"уточн(?:ю|им|ит)\s+(?:у|в|по)",
    r"прош(?:ел|ла|ло|ли)",
    r"ответ(?:ит|ят|им|ил|ила|или)",
    r"готово",
    r"в работе",
    r"считайте",
    r"договорились",
    r"(?:ожидайте|ждите)\s+(?:звонк|доставк|курьер|сообщен|письм|ответ)[а-я]*",
)
ACTION_CLAIM = re.compile(r"\b(?:" + "|".join(ACTION_CLAIM_PATTERNS) + r")\b")
ONGOING_ACTION_PATTERNS = (
    r"перезванива(?:ю|ем|ет|ют)",
    r"звон(?:ю|им|ит|ят)",
    r"приезжа(?:ю|ем|ет|ют)",
    r"выезжа(?:ю|ем|ет|ют)",
    r"отправля(?:ю|ем|ет|ют)",
    r"оформля(?:ю|ем|ет|ют)",
    r"записыва(?:ю|ем|ет|ют)",
    r"доставля(?:ю|ем|ет|ют)",
    r"связыва(?:юсь|емся|ется|ются)",
    r"переда(?:ю|ем|ет|ют)",
    r"пиш(?:у|ем|ет|ут)",
    r"готов(?:лю|им|ит|ят)",
    r"брониру(?:ю|ем|ет|ют)",
    r"возвраща(?:ю|ем|ет|ют)",
)
ONGOING_ACTION = re.compile(r"\b(?:" + "|".join(ONGOING_ACTION_PATTERNS) + r")\b")
ADDRESSEE = re.compile(r"\b(?:вам|вас|ваш|ваша|ваше|вашу|ваши|вашей|вашего|вашему|вами|тебе|тебя|твой|твою)\b")
OFFERED_ACTION = re.compile(
    r"\b(?:записать|оформить|отправить|прислать|передать|перезвонить|забронировать|зарегистрировать|перевести|"
    r"соединить|доставить|напомнить|сообщить|подтвердить|отменить|перенести)\s+(?:вас|вам|тебе|тебя)\b"
)


def spoken_form(text: str) -> str:
    return text.lower().replace("ё", "е")


def spoken_sentences(text: str) -> list[str]:
    return re.split(r"[.!?;]", spoken_form(text))


def kb_answer_claims_action(text: str) -> bool:
    spoken = spoken_form(text)
    if ACTION_CLAIM.search(spoken) is not None or OFFERED_ACTION.search(spoken) is not None:
        return True
    return any(
        ONGOING_ACTION.search(sentence) is not None and ADDRESSEE.search(sentence) is not None
        for sentence in spoken_sentences(text)
    )
