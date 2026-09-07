import logging
import math

from src.enums.common import CountryCodeEnum
from src.enums.telephony import CallDirectionEnum
from src.utils.phone_geo import country_for_e164

logger = logging.getLogger(__name__)

EXOLVE_VOICE_TARIFF_URL = "https://community.exolve.ru/tariffs/api/voice/"
EXOLVE_OUTBOUND_TARIFF_URL = "https://community.exolve.ru/uploads/VOIP_Exolve_01_01_2026_ea93fe2f76.pdf"
EXOLVE_MARKING_TARIFF_URL = "https://exolve.ru/tariffs/"
EXOLVE_TARIFF_CHECKED_ON = "2026-09-06"
EXOLVE_OUTBOUND_EFFECTIVE_ON = "2026-01-01"
EXOLVE_INBOUND_TOLLFREE = 3.05
EXOLVE_MARKING_RUB_PER_ATTEMPT = 0.30

# ₽/min, VAT-inclusive (МТС Exolve VOIP tariff). Internal cost attribution (CostEvent), not customer
# billing — so erring high (e.g. conservative KZ_MOBILE) is the safe direction.
RU_MOBILE = 1.76  # +7 9xx — flat across all federal districts
KZ_LANDLINE = 6.32  # +7 7[12]x (Almaty 727, Astana 7172, …)
KZ_MOBILE = 36.97  # +7 7xx mobile — generic «моб.»; conservative vs named operators (Altel 28.61 /
#   KarTel 26.07 / K'Cell 28.41). Exact operator needs a per-call Number Lookup — TODO if KZ volume grows.
BY_LANDLINE = 56.43  # +375 fixed
BY_MOBILE = 55.46  # +375 25/29/33/44

# RU landline (+7 3/4/8xx geographic) by Exolve direction code, longest-prefix matched against the dialed
# number (codes carry the leading 7; a 5-6 digit city code wins over its 4-digit oblast zone). Source:
# МТС Exolve «Исходящий вызов на любые номера РФ» VOIP tariff, 2026-01-01.
RU_LANDLINE_RATES: dict[str, float] = {
    "7301": 2.76,  # Республика Бурятия
    "73012": 1.72,  # Улан-Удэ
    "7302": 2.83,  # Забайкальский край
    "73022": 1.70,  # Чита
    "7336": 4.02,  # Байконур
    "7341": 1.48,  # Республика Удмуртия
    "73412": 1.23,  # Ижевск
    "7342": 2.68,  # Пермский край
    "73422": 0.80,  # Пермь
    "7343": 1.75,  # Свердловская область
    "73432": 0.79,  # Екатеринбург
    "73433": 0.79,  # Екатеринбург
    "7345": 3.02,  # Тюменская область
    "73452": 0.79,  # Тюмень
    "7346": 2.87,  # Ханты-Мансийский АО
    "73462": 1.14,  # Сургут
    "7347": 2.15,  # Республика Башкортостан
    "73472": 1.70,  # Уфа
    "7349": 2.74,  # Ямало Ненецкий АО
    "734922": 2.73,  # Салехард
    "7351": 2.26,  # Челябинская область
    "73512": 0.76,  # Челябинск
    "73517": 0.76,  # Челябинск
    "7352": 2.57,  # Курганская область
    "73522": 0.89,  # Курган
    "7353": 1.50,  # Оренбургская область
    "73532": 1.22,  # Оренбург
    "7365": 1.80,  # Республика Крым
    "7381": 2.38,  # Омская область
    "73812": 1.25,  # Омск
    "7382": 2.84,  # Томская область
    "73822": 1.69,  # Томск
    "7383": 2.51,  # Новосибирская область
    "73832": 1.23,  # Новосибирск
    "73833": 1.23,  # Новосибирск
    "7384": 2.25,  # Кемеровская область
    "73842": 1.39,  # Кемерово
    "7385": 2.33,  # Алтайский край
    "73852": 1.40,  # Барнаул
    "7388": 2.29,  # Республика Алтай
    "73882": 1.40,  # Горно-Алтайск
    "7390": 2.81,  # Республика Хакасия
    "73902": 1.78,  # Абакан
    "7391": 2.43,  # Красноярский край
    "73912": 1.61,  # Красноярск
    "7394": 2.66,  # Республика Тыва
    "73942": 1.79,  # Кызыл
    "7395": 2.68,  # Иркутская область
    "73952": 1.06,  # Иркутск
    "7401": 1.51,  # Калининградская область
    "74012": 1.30,  # Калининград
    "7411": 2.93,  # Республика Саха (Якутия)
    "74112": 2.93,  # Якутск
    "7413": 2.87,  # Магаданская область
    "74132": 2.91,  # Магадан
    "7415": 2.83,  # Камчатский край
    "74152": 2.59,  # Петропавловск-Камчатский
    "7416": 2.81,  # Амурская область
    "74162": 2.71,  # Благовещенск
    "7421": 2.83,  # Хабаровский Край
    "74212": 1.68,  # Хабаровск
    "7423": 2.83,  # Приморский край
    "74232": 2.32,  # Владивосток
    "7424": 2.88,  # Сахалинская область
    "74242": 2.85,  # Южно-Сахалинск
    "7426": 2.87,  # Еврейская АО
    "74262": 2.93,  # Биробиджан
    "7427": 2.89,  # Чукотский АО
    "74272": 2.93,  # Анадырь
    "7471": 1.58,  # Курская область
    "74712": 1.31,  # Курск
    "7472": 1.55,  # Белгородская область
    "74722": 1.21,  # Белгород
    "7473": 1.51,  # Воронежская область
    "74732": 1.13,  # Воронеж
    "7474": 1.57,  # Липецкая область
    "74742": 1.21,  # Липецк
    "7475": 1.56,  # Тамбовская область
    "74752": 1.21,  # Тамбов
    "7477": 2.89,  # ВыдМГ (Газтелеком) - Москва
    "7481": 1.60,  # Смоленская область
    "74812": 1.22,  # Смоленск
    "7482": 1.59,  # Тверская область
    "74822": 1.16,  # Тверь
    "7483": 1.59,  # Брянская область
    "74832": 1.14,  # Брянск
    "7484": 1.63,  # Калужская область
    "74842": 1.31,  # Калуга
    "7485": 1.62,  # Ярославская область
    "74852": 1.14,  # Ярославль
    "7486": 1.57,  # Орловская область
    "74862": 1.32,  # Орел
    "7487": 1.63,  # Тульская область
    "74872": 1.13,  # Тула
    "7491": 1.63,  # Рязанская область
    "74912": 1.14,  # Рязань
    "7492": 1.60,  # Владимирская область
    "74922": 1.24,  # Владимир
    "7493": 1.65,  # Ивановская область
    "74932": 1.05,  # Иваново
    "7494": 1.49,  # Костромская область
    "74942": 1.23,  # Кострома
    "7495": 0.85,  # Москва
    "7496": 1.52,  # Московская область
    "7498": 1.52,  # Московская область
    "7499": 0.85,  # Москва
    "7811": 1.50,  # Псковская область
    "78112": 1.43,  # Псков
    "7812": 0.75,  # Санкт-Петербург
    "7813": 1.51,  # Ленинградская область
    "7814": 2.42,  # Республика Карелия
    "78142": 2.20,  # Петрозаводск
    "7815": 2.45,  # Мурманская область
    "78152": 1.88,  # Мурманск
    "7816": 1.50,  # Новгородская область
    "78162": 1.41,  # Новгород Великий
    "7817": 1.50,  # Вологодская область
    "78172": 1.36,  # Вологда
    "7818": 2.69,  # Архангельская область
    "78182": 1.86,  # Архангельск
    "781853": 2.07,  # Нарьян-Мар
    "781857": 3.52,  # Ненецкий АО
    "7820": 1.50,  # Вологодская область
    "78202": 1.40,  # Череповец
    "7821": 2.71,  # Республика Коми
    "78212": 2.02,  # Сыктывкар
    "7831": 1.60,  # Нижегородская область
    "78312": 1.27,  # Н. Новгород
    "78314": 1.27,  # Н. Новгород
    "7833": 1.48,  # Кировская область
    "78332": 1.30,  # Киров
    "7834": 1.57,  # Республика Мордовия
    "78342": 1.41,  # Саранск
    "7835": 1.66,  # Чувашская Республика
    "78352": 1.32,  # Чебоксары
    "7836": 1.59,  # Республика Марий Эл
    "78362": 1.42,  # Йошкар-Ола
    "7841": 1.54,  # Пензенская область
    "78412": 1.24,  # Пенза
    "7842": 1.49,  # Ульяновская область
    "78422": 1.25,  # Ульяновск
    "7843": 1.69,  # Республика Татарстан
    "78432": 1.55,  # Казань
    "78435": 1.55,  # Казань
    "7844": 1.55,  # Волгоградская область
    "78442": 1.37,  # Волгоград
    "7845": 1.52,  # Саратовская область
    "78452": 1.21,  # Саратов
    "7846": 1.48,  # Самарская область
    "78462": 1.15,  # Самара
    "78463": 1.15,  # Самара
    "78469": 1.15,  # Самара
    "7847": 1.41,  # Республика Калмыкия
    "78472": 1.41,  # Элиста
    "7848": 1.48,  # Самарская область
    "78482": 1.36,  # Тольятти
    "7851": 1.55,  # Астраханская область
    "78512": 1.39,  # Астрахань
    "7855": 1.69,  # Республика Татарстан
    "78552": 1.55,  # Набережные Челны
    "7856": 1.55,  # Ростовская область
    "7857": 1.55,  # Ростовская область
    "7860": 1.80,  # Республика Крым
    "7861": 1.55,  # Краснодарский край
    "78612": 0.99,  # Краснодар
    "786199": 0.99,  # Краснодар
    "7862": 1.55,  # Сочи
    "7863": 1.55,  # Ростовская область
    "78632": 1.20,  # Ростов-на-Дону
    "78633": 1.20,  # Ростов-на-Дону
    "7865": 1.42,  # Ставропольский край
    "78652": 1.17,  # Ставрополь
    "7866": 1.40,  # Кабардино-Балкарская Республика
    "78662": 1.38,  # Нальчик
    "7867": 1.40,  # Республика Северная Осетия
    "78672": 1.40,  # Владикавказ
    "7869": 1.80,  # Севастополь
    "7871": 1.33,  # Чеченская Республика
    "78712": 1.26,  # Грозный
    "7872": 1.38,  # Республика Дагестан
    "78722": 1.39,  # Махачкала
    "7873": 1.39,  # Республика Ингушетия
    "78732": 1.43,  # Назрань
    "7877": 1.39,  # Республика Адыгея
    "78772": 1.39,  # Майкоп
    "7878": 1.38,  # Карачаево-Черкесская Республика
    "78782": 1.38,  # Черкесск
    "7879": 1.42,  # Ставропольский край
    "787922": 1.39,  # Пятигорск Мин.воды
}

BY_MOBILE_PREFIXES = ("37525", "37529", "37533", "37544")
KZ_FIXED_THIRD = frozenset("12")  # +7 7[1,2]x = KZ fixed lines; the rest of +7 7xx = KZ mobile


def exolve_call_cost_rub(called_number: str, duration_seconds: int) -> float | None:
    if duration_seconds < 0:
        raise ValueError("Call duration cannot be negative")
    if duration_seconds < 3 or called_number.startswith("+7800"):
        return 0.0
    rate = _rate_rub_per_min(called_number)
    if rate is None:
        return None
    return round(math.ceil(duration_seconds / 60) * rate, 2)


def exolve_voice_cost_rub(called_number: str, duration_seconds: int, direction: CallDirectionEnum) -> float | None:
    if direction is CallDirectionEnum.OUTGOING:
        return exolve_call_cost_rub(called_number, duration_seconds)
    if duration_seconds < 0:
        raise ValueError("Call duration cannot be negative")
    if duration_seconds == 0:
        return 0.0
    if called_number.startswith(("+7800", "+7804")):
        return round(math.ceil(duration_seconds / 60) * EXOLVE_INBOUND_TOLLFREE, 2)
    return None


def exolve_marking_cost_rub(called_number: str) -> float | None:
    if (
        called_number.startswith("+79")
        and not called_number.startswith(("+7954", "+79971", "+79976"))
        and len(called_number) == 12
    ):
        return EXOLVE_MARKING_RUB_PER_ATTEMPT
    return None


def _ru_landline_rate(digits: str) -> float | None:
    # Longest-prefix match: a city code (5-6 digits) takes precedence over its 4-digit oblast zone.
    for n in (6, 5, 4):
        rate = RU_LANDLINE_RATES.get(digits[:n])
        if rate is not None:
            return rate
    return None


def _rate_rub_per_min(called_number: str) -> float | None:
    digits = called_number.lstrip("+")
    match country_for_e164(called_number):
        case CountryCodeEnum.BY:
            return BY_MOBILE if digits.startswith(BY_MOBILE_PREFIXES) else BY_LANDLINE
        case CountryCodeEnum.KZ:  # +7 7[12]x = KZ fixed, rest of +7 7xx = KZ mobile
            return KZ_LANDLINE if digits[2:3] in KZ_FIXED_THIRD else KZ_MOBILE
        case CountryCodeEnum.RU:
            if digits.startswith(("7954", "79971", "79976")):
                return None
            if digits[1:2] == "9":  # RU mobile
                return RU_MOBILE
            if digits[1:2] == "8" and digits[2:3] == "0":  # +7 80x special-services (toll-free/premium)
                logger.warning(
                    f"Exolve pricing: +7 80x special-service range, not a normal destination: {called_number}"
                )
                return None
            return _ru_landline_rate(digits)  # RU landline (+7 3/4/8xx geographic)
        case _:
            logger.warning(f"Exolve pricing: destination outside RU/KZ/BY allowlist: {called_number}")
            return None
