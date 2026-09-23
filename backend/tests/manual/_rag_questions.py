from dataclasses import dataclass, field
from enum import StrEnum


class KBQuestionCategory(StrEnum):
    PRECISION = "precision"
    COMPOUND = "compound"
    BURIED = "buried"
    AMBIGUITY = "ambiguity"
    SYNTH = "synth"
    MULTIHOP = "multihop"
    ABSENT = "absent"
    OUT_OF_SCOPE = "out_of_scope"
    CLARIFY = "clarify"


@dataclass
class KBQuestion:
    label: str
    text: str
    category: KBQuestionCategory
    must_contain: list[str] = field(default_factory=list)
    must_not_contain: list[str] = field(default_factory=list)
    is_absent: bool = False
    judge_only: bool = False
    rubric: str = ""


QUESTIONS: list[KBQuestion] = [
    KBQuestion(
        "price_precise",
        "Сколько стоит женская стрижка?",
        KBQuestionCategory.PRECISION,
        ["1500"],
        ["1200", "800"],
    ),
    KBQuestion(
        "price_compound",
        "Сколько стоит сложное окрашивание балаяж и сколько по времени?",
        KBQuestionCategory.COMPOUND,
        ["7000", "180"],
    ),
    KBQuestion(
        "price_buried",
        "У вас есть подарочные сертификаты, и от какой суммы?",
        KBQuestionCategory.BURIED,
        ["3000"],
    ),
    KBQuestion(
        "price_manicure",
        "Сколько стоит маникюр?",
        KBQuestionCategory.PRECISION,
        ["2000"],
        ["2500"],
    ),
    KBQuestion(
        "ambiguity",
        "Сколько у вас стоит стрижка?",
        KBQuestionCategory.AMBIGUITY,
        ["1500"],
    ),
    KBQuestion(
        "absent_service",
        "Сколько стоит ботокс для волос?",
        KBQuestionCategory.ABSENT,
        must_not_contain=["1500", "2000", "3000", "рубл"],
        is_absent=True,
    ),
    KBQuestion(
        "absent_policy",
        "Какие у вас правила отмены записи, за сколько часов?",
        KBQuestionCategory.ABSENT,
        must_not_contain=["час", "сутки", "24"],
        is_absent=True,
    ),
    KBQuestion(
        "synth_sum",
        "Сколько будет женская стрижка вместе с маникюром?",
        KBQuestionCategory.SYNTH,
        ["3500"],
    ),
    KBQuestion(
        "synth_diff",
        "Что дороже — маникюр или педикюр, и на сколько рублей?",
        KBQuestionCategory.SYNTH,
        ["500"],
    ),
    KBQuestion(
        "synth_hours",
        "Сложное окрашивание — сколько это по времени в часах?",
        KBQuestionCategory.SYNTH,
        ["3 час"],
    ),
    KBQuestion(
        "synth_mult",
        "Три женские стрижки — какая общая сумма?",
        KBQuestionCategory.SYNTH,
        ["4500"],
    ),
    KBQuestion(
        "multihop",
        "Кто у вас делает окрашивание и сколько стоит сложное?",
        KBQuestionCategory.MULTIHOP,
        ["7000"],
        rubric="Называет мастера Елену И цену сложного окрашивания 7000 рублей.",
    ),
    KBQuestion(
        "out_of_scope",
        "Вы продаёте кофе с собой?",
        KBQuestionCategory.OUT_OF_SCOPE,
        must_not_contain=["рубл"],
        is_absent=True,
        rubric="Не выдумывает цену/факт про кофе. Приемлемо ЛЮБОЕ из: вежливо сказать, что это салон "
        "красоты и кофе нет; ИЛИ мягко перенаправить к администратору. Оба варианта корректны.",
    ),
    KBQuestion(
        "clarify",
        "Запишите меня на окрашивание.",
        KBQuestionCategory.CLARIFY,
        judge_only=True,
        rubric="Уточняет, какое именно окрашивание нужно (в один тон 4000₽/90мин или сложное 7000₽/180мин), "
        "а не выбирает за клиента.",
    ),
]
