import re

import pytest

from src.ai.prompt_assembler import KB_DENIAL_PATTERN, KB_FACT_DENIAL_PATTERN, KNOWLEDGE_BASE_HINT

DENIALS = [
    "К сожалению, я этого не знаю.",
    "Я не в курсе.",
    "Про парковку у нас ничего нет.",
    "Боюсь, не смогу ответить.",
    "Я не нашла ничего по этому вопросу.",
    "Ничего не нашла по вашему вопросу.",
    "Не подскажу, у меня нет такой информации.",
    "У меня нет информации об этом.",
    "Я не нашла информации по этому вопросу.",
    "Я не нашёл информации по этому вопросу.",
    "Затрудняюсь ответить.",
    "Не могу сказать точно.",
    "В базе знаний таких данных нет.",
    "Такими сведениями я не располагаю.",
]

ANSWERS = [
    "Стрижка стоит 1500 рублей.",
    "Записала вас на четверг в 15:00.",
    "Да, мы делаем маникюр и педикюр.",
    "Я знаю, что вы записаны на завтра.",
    "Мы работаем с девяти до девяти.",
    "Конечно, подскажу: администратор на месте до восьми.",
    "Адрес: Ленина, дом три.",
    "Курс лечения занимает три недели.",
]


@pytest.mark.parametrize("line", DENIALS)
def test_a_denial_the_model_actually_speaks_is_detected(line):
    assert KB_FACT_DENIAL_PATTERN.search(line)


@pytest.mark.parametrize("line", ANSWERS)
def test_a_real_answer_is_never_mistaken_for_a_denial(line):
    assert not KB_DENIAL_PATTERN.search(line)


def test_the_detector_and_the_prompt_it_watches_cannot_drift_apart():
    taught = re.findall(r"(?:например: |или )«([^»]+)»", KNOWLEDGE_BASE_HINT)
    examples = [phrase for phrase in taught if "не подскажу" in phrase or "не знаю" in phrase]

    assert len(examples) >= 2
    assert [phrase for phrase in examples if KB_DENIAL_PATTERN.search(phrase)] == examples
