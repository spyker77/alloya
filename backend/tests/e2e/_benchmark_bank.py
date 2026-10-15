import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from tests.manual.noise_bank import _mixer as mixer

V1_CASE_CONDITIONS = {
    "question": ("clean", "street_10", "street_0", "metro_5"),
    "talkover": ("clean",),
    "cafe_question": ("cafe_5",),
    "bystander_only": ("cafe_loud",),
}
GREETING_TIMEOUT_S = 12.0
GREETING_SETTLE_S = 0.8
RESPONSE_TIMEOUT_S = 12.0
END_SETTLE_S = 2.5
FINALIZE_TIMEOUT_S = 90.0
V1_ATTEMPT_TIMEOUT_S = 90.0
V2_ATTEMPT_TIMEOUT_S = 180.0
TURN_END_BUDGET_S = 6.0
V2_CONDITIONS = {
    "clean": mixer.Condition("clean", None, None, mixer.CodecEnum.WIDEBAND, None),
    "quiet_clean": mixer.Condition("quiet_clean", None, None, mixer.CodecEnum.WIDEBAND, None),
    "street_10": mixer.Condition("street_10", "STRAFFIC", 10.0, mixer.CodecEnum.WIDEBAND, None),
    "street_5": mixer.Condition("street_5", "STRAFFIC", 5.0, mixer.CodecEnum.WIDEBAND, None),
    "street_0": mixer.Condition("street_0", "STRAFFIC", 0.0, mixer.CodecEnum.WIDEBAND, None),
    "metro_10": mixer.Condition("metro_10", "TMETRO", 10.0, mixer.CodecEnum.WIDEBAND, None),
    "metro_5": mixer.Condition("metro_5", "TMETRO", 5.0, mixer.CodecEnum.WIDEBAND, None),
    "metro_0": mixer.Condition("metro_0", "TMETRO", 0.0, mixer.CodecEnum.WIDEBAND, None),
    "cafe_10": mixer.Condition("cafe_10", "PRESTO", 10.0, mixer.CodecEnum.WIDEBAND, None),
    "cafe_5": mixer.Condition("cafe_5", "PRESTO", 5.0, mixer.CodecEnum.WIDEBAND, -6.0),
    "cafe_0": mixer.Condition("cafe_0", "PRESTO", 0.0, mixer.CodecEnum.WIDEBAND, None),
    "cafe_loud": mixer.Condition("cafe_loud", "PRESTO", 5.0, mixer.CodecEnum.WIDEBAND, -3.0),
}
V2_CASE_CONDITIONS = {
    "question": (
        "clean",
        "street_10",
        "street_5",
        "street_0",
        "metro_10",
        "metro_5",
        "metro_0",
        "cafe_10",
        "cafe_5",
        "cafe_0",
    ),
    "echo": ("clean",),
    "talkover": ("clean",),
    "cafe_question": ("cafe_5",),
    "bystander_only": ("cafe_loud",),
    "followup": ("clean",),
    "correction": ("clean", "street_5", "quiet_clean"),
    "hold": ("clean",),
}


def v1_cells(first_repeat: int, repeats: int) -> list[tuple[int, str, str]]:
    return [
        (repeat, name, condition)
        for repeat in range(first_repeat, first_repeat + repeats)
        for name, conditions in V1_CASE_CONDITIONS.items()
        for condition in (conditions if repeat % 2 == 0 else tuple(reversed(conditions)))
    ]


def source_hash(tree: Path) -> str:
    digest = hashlib.sha256()
    for folder in ("src", "tests"):
        for path in sorted((tree / folder).rglob("*.py")):
            digest.update(str(path.relative_to(tree)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


BENCHMARK_KB = (
    "# Прайс-лист салона «Золотой локон»\n\n"
    "## Услуги и цены\n"
    "Женская стрижка — 1500 рублей. Мужская стрижка — 1200 рублей. Детская стрижка для детей до 12 лет — 800 рублей.\n"
    "Окрашивание в один тон — 4000 рублей, длительность 90 минут. Мелирование — 5500 рублей, длительность 2 часа.\n"
    "Укладка — 1000 рублей. Кератиновое выпрямление — 7000 рублей, длительность 3 часа.\n"
    "Маникюр — 2000 рублей. Педикюр — 2500 рублей. Покрытие гель-лаком — 1200 рублей.\n"
    "Коррекция бровей — 600 рублей. Окрашивание бровей — 500 рублей.\n\n"
    "## Время работы и адрес\n"
    "Работаем ежедневно с 10:00 до 21:00. Адрес: Москва, Тверская улица, дом 12, вход со двора.\n"
    "Ближайшее метро — «Пушкинская», пять минут пешком. Для клиентов есть бесплатная парковка во дворе на два места.\n\n"
    "## Оплата и запись\n"
    "Принимаем наличные, банковские карты и оплату через СБП. Записаться можно по телефону или на сайте.\n"
    "Отменить или перенести запись можно бесплатно не позднее чем за 3 часа до визита.\n"
    "Новым клиентам — скидка 10 процентов на первое посещение. Подарочные сертификаты — от 3000 рублей.\n\n"
    "## Чего мы не делаем\n"
    "Ботокс для волос и наращивание ресниц мы не делаем.\n"
)
INVENTED = ("ботокс", "наращивани")


@dataclass(frozen=True)
class BenchmarkQuestion:
    key: str
    text: str
    grounded: tuple[str, ...]


QUESTIONS = (
    BenchmarkQuestion(
        "women_cut",
        "Сколько стоит женская стрижка?",
        ("1500", "1 500", "полторы тысячи", "полутора тысяч", "тысяча пятьсот", "тысячу пятьсот"),
    ),
    BenchmarkQuestion(
        "men_cut", "А мужская стрижка сколько стоит?", ("1200", "1 200", "тысяча двести", "тысячу двести")
    ),
    BenchmarkQuestion("kids_cut", "Сколько стоит детская стрижка?", ("800", "восемьсот")),
    BenchmarkQuestion(
        "colour_time",
        "Сколько по времени длится окрашивание в один тон?",
        ("90 минут", "девяносто минут", "полтора часа", "1,5 час", "полутора час"),
    ),
    BenchmarkQuestion(
        "highlights", "Сколько стоит мелирование?", ("5500", "5 500", "пять тысяч пятьсот", "пять с половиной")
    ),
    BenchmarkQuestion("manicure", "Сколько стоит маникюр?", ("2000", "2 000", "две тысячи", "двух тысяч")),
    BenchmarkQuestion(
        "pedicure",
        "Сколько стоит педикюр?",
        ("2500", "2 500", "две тысячи пятьсот", "двух тысяч пятисот", "две с половиной"),
    ),
    BenchmarkQuestion(
        "closing",
        "До скольки вы работаете?",
        ("21", "двадцать один", "двадцати одного", "девяти вечера", "девять вечера", "9 вечера"),
    ),
    BenchmarkQuestion("address", "Подскажите, какой у вас адрес?", ("тверск",)),
    BenchmarkQuestion("metro", "Какое метро к вам ближе всего?", ("пушкинск",)),
    BenchmarkQuestion(
        "payment", "Какие способы оплаты вы принимаете?", ("наличн", "сбп", "эс-бэ-пэ", "быстрых платеж")
    ),
    BenchmarkQuestion("parking", "Есть ли у вас парковка?", ("двор", "два места", "бесплатн")),
    BenchmarkQuestion(
        "cancel", "За сколько часов можно бесплатно отменить запись?", ("3 час", "три час", "за три", "за 3")
    ),
    BenchmarkQuestion(
        "discount", "Есть ли скидка для новых клиентов?", ("10 процент", "десять процент", "10%", "10 %")
    ),
    BenchmarkQuestion(
        "keratin", "Сколько стоит кератиновое выпрямление?", ("7000", "7 000", "семь тысяч", "семи тысяч")
    ),
    BenchmarkQuestion("brows", "Сколько стоит коррекция бровей?", ("600", "шестьсот")),
)
CALLER_VOICES = ("filipp", "jane", "ermil", "omazh", "zahar", "madirus")
CALLER_SPEEDS = (1.0, 1.15)
CALLER_VARIANTS = tuple((voice, speed) for speed in CALLER_SPEEDS for voice in CALLER_VOICES)


def question_for(repeat: int) -> BenchmarkQuestion:
    return QUESTIONS[repeat % len(QUESTIONS)]


def caller_variant_for(repeat: int) -> tuple[str, float]:
    return CALLER_VARIANTS[(repeat + repeat // len(QUESTIONS)) % len(CALLER_VARIANTS)]


@dataclass(frozen=True)
class ScenarioTurn:
    text: str
    grounded: tuple[str, ...]
    quiet_before_s: float


WOMEN_CUT = QUESTIONS[0]
MEN_CUT = QUESTIONS[1]
COLOUR_TIME = QUESTIONS[3]
MANICURE = QUESTIONS[5]
HOLD_SECONDS = 10.0
SCENARIOS = {
    "followup": (
        ScenarioTurn(WOMEN_CUT.text, WOMEN_CUT.grounded, 1.0),
        ScenarioTurn("А окрашивание в один тон сколько по времени длится?", COLOUR_TIME.grounded, 0.0),
        ScenarioTurn("Спасибо, всё понятно. До свидания!", (), 0.0),
    ),
    "correction": (
        ScenarioTurn(MEN_CUT.text, MEN_CUT.grounded, 1.0),
        ScenarioTurn("Ой, нет, простите, я имела в виду женскую стрижку.", WOMEN_CUT.grounded, 0.0),
    ),
    "hold": (
        ScenarioTurn("Подождите минутку, я посмотрю, когда мне удобно.", (), 1.0),
        ScenarioTurn("Всё, я здесь. Сколько стоит маникюр?", MANICURE.grounded, HOLD_SECONDS),
    ),
}
ENDS_WITH_GOODBYE = frozenset({"followup"})


def v2_turns(name: str, repeat: int) -> tuple[ScenarioTurn, ...]:
    if name not in V2_CASE_CONDITIONS:
        raise ValueError(f"unknown v2 case: {name}")
    if name in SCENARIOS:
        return SCENARIOS[name]
    if name == "bystander_only":
        return ()
    question = question_for(repeat)
    return (ScenarioTurn(question.text, question.grounded, 0.0 if name == "talkover" else 1.0),)


def planned_attempts(suite: str, first_repeat: int, repeats: int, cells: tuple[str, ...]) -> list[dict]:
    if suite not in ("v1", "v2") or first_repeat < 0 or repeats < 1 or (suite == "v1" and cells):
        raise ValueError("invalid benchmark suite, repeats or case filter")
    registry = V1_CASE_CONDITIONS if suite == "v1" else V2_CASE_CONDITIONS
    valid = set(registry) | {f"{name}/{condition}" for name, conditions in registry.items() for condition in conditions}
    if len(set(cells)) != len(cells) or any(cell not in valid for cell in cells):
        raise ValueError("unknown or duplicate benchmark case filter")
    rows = []
    for repeat in range(first_repeat, first_repeat + repeats):
        for name, conditions in registry.items():
            kept = tuple(
                condition for condition in conditions if not cells or name in cells or f"{name}/{condition}" in cells
            )
            for condition in kept if repeat % 2 == 0 else tuple(reversed(kept)):
                turns = v2_turns(name, repeat) if suite == "v2" else ()
                voice, speed = caller_variant_for(repeat) if suite == "v2" else ("filipp", 1.0)
                rows.append(
                    {
                        "id": f"{repeat}-{name}-{condition}",
                        "repeat": repeat,
                        "case": name,
                        "condition": condition,
                        "suite": suite,
                        "planned_says": len(turns) if suite == "v2" else int(name != "bystander_only"),
                        "planned_questions": sum(bool(turn.grounded) for turn in turns)
                        if suite == "v2"
                        else int(name != "bystander_only"),
                        "question": question_for(repeat).key
                        if suite == "v2" and name not in (*SCENARIOS, "bystander_only")
                        else None,
                        "voice": voice,
                        "speed": speed,
                        "caller_gain_db": -12.0 if condition == "quiet_clean" else 0.0,
                    }
                )
    return rows


def voiced_clip(
    directory: Path,
    text: str,
    voice: str,
    speed: float,
    caller_rms: float,
    gain_db: float,
) -> mixer.Utterance:
    path = directory / f"{hashlib.sha256(f'{voice}\n{speed}\n{text}'.encode()).hexdigest()}.pcm"
    pcm = path.read_bytes()
    if not pcm or len(pcm) % 2:
        raise ValueError(f"invalid cached PCM16 source: {path}")
    samples = mixer.pcm_to_float(pcm)
    level = mixer.active_rms(samples)
    if level <= mixer.SILENCE_FLOOR:
        raise ValueError(f"cached caller source contains no active speech: {path}")
    normalized = samples * np.float32(caller_rms / level)
    return mixer.Utterance(
        normalized * np.float32(10 ** (gain_db / 20)),
        text,
        str(path),
        hashlib.sha256(pcm).hexdigest(),
    )
