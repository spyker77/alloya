import ast
import re
from pathlib import Path

from src.ai.grounding import spoken_digits
from src.utils.phone import normalize_to_e164

BACKEND = Path(__file__).resolve().parents[1]
REACHABLE_ROOTS = ("src", "tests/manual", "tests/e2e")
RESERVED_E164 = ("+7000", "+37500")
WRITTEN = re.compile(r"(?<![\d.])\+?([78]\d{10})(?!\d)")
DICTATED = re.compile(r"(?<!\d)([78]\d{10})(?!\d)")
TARIFF_PREFIX_SAMPLES = {
    "tests/manual/sim_unit_economics.py": "exolve_call_cost_rub prices by ABC/DEF prefix — 79 mobile and 7495 Moscow ARE the inputs under test"
}


def dials_a_stranger(number: str) -> bool:
    return not normalize_to_e164(number).startswith(RESERVED_E164)


def written_numbers(text: str) -> list[str]:
    return [match.group(1) for match in WRITTEN.finditer(text)]


def dictated_numbers(tree: ast.Module) -> list[str]:
    return [
        match.group(1)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for match in DICTATED.finditer(spoken_digits(node.value))
    ]


def phone_numbers() -> list[tuple[str, str]]:
    found = []
    for root in REACHABLE_ROOTS:
        for path in sorted((BACKEND / root).rglob("*.py")):
            module = str(path.relative_to(BACKEND))
            text = path.read_text(encoding="utf-8")
            numbers = written_numbers(text) + dictated_numbers(ast.parse(text))
            found.extend((module, number) for number in numbers)
    return found


def test_every_phone_number_a_model_can_read_or_say_reaches_nobody():
    routable = [
        f"{module} {number} -> {normalize_to_e164(number)}"
        for module, number in phone_numbers()
        if dials_a_stranger(number) and module not in TARIFF_PREFIX_SAMPLES
    ]

    assert routable == []


def test_the_guard_can_see_the_numbers_it_claims_to_check():
    assert len(phone_numbers()) >= 40


def test_the_guard_reads_a_number_dictated_in_russian_words():
    dictation = "перезвоните на восемь девятьсот пятьдесят три пятьсот девяносто три ноль ноль девяносто восемь"

    assert dictated_numbers(ast.parse(f"X = {dictation!r}")) == ["89535930098"]


def test_the_reserved_range_is_the_one_the_pipeline_resolves_to():
    assert not dials_a_stranger("+70001234567")
    assert not dials_a_stranger("70001234567")
    assert not dials_a_stranger("80001234567")
    assert dials_a_stranger("89535930098")


def test_every_exemption_names_a_file_that_still_holds_a_real_number():
    unused = [
        module
        for module in TARIFF_PREFIX_SAMPLES
        if not any(m == module and dials_a_stranger(n) for m, n in phone_numbers())
    ]

    assert unused == []
