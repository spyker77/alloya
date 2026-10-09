import ast
import re
from pathlib import Path

from src.ai.grounding import spoken_digits
from src.utils.phone import normalize_to_e164

BACKEND = Path(__file__).resolve().parents[1]
REACHABLE_ROOTS = ("src", "tests/manual", "tests/e2e")
DIAL_TEST_MODULES = (
    "tests/services/test_dial.py",
    "tests/api/test_calls.py",
    "tests/test_mcp_server.py",
    "tests/test_mcp_server_dedup_window.py",
    "tests/services/test_call.py",
)
RESERVED_E164 = ("+7000", "+37500")
WRITTEN = re.compile(r"(?<![\d.])\+?([78]\d{10})(?!\d)")
DICTATED = re.compile(r"(?<!\d)([78]\d{10})(?!\d)")
PLUS_NUMBER = re.compile(r"\+\d{7,15}(?!\d)")
TARIFF_PREFIX_SAMPLES = {
    "tests/manual/sim_unit_economics.py": "exolve_call_cost_rub prices by ABC/DEF prefix — 79 mobile and 7495 Moscow ARE the inputs under test"
}
DESTINATION_PREFIX_SAMPLES = {
    ("tests/services/test_dial.py", "test_place_outbound_call_blocks_foreign_destination"): (
        {"+12025551234"},
        "the unsupported country is the rejection input",
    ),
    ("tests/services/test_dial.py", "test_place_outbound_call_blocks_premium_destination"): (
        {"+78031234567"},
        "the premium prefix is the rejection input",
    ),
    ("tests/test_mcp_server.py", "test_make_call_blocks_foreign_destination"): (
        {"+12025551234"},
        "the unsupported country is the rejection input",
    ),
    ("tests/test_mcp_server.py", "test_make_call_blocks_premium_destination"): (
        {"+78031234567"},
        "the premium prefix is the rejection input",
    ),
    ("tests/test_mcp_server.py", "test_mcp_protocol_end_to_end"): (
        {"+12025551234"},
        "the SDK journey includes a blocked-country error",
    ),
    ("tests/api/test_calls.py", "test_dial_blocks_foreign_destination"): (
        {"+12025550123"},
        "the unsupported country is the rejection input",
    ),
    ("tests/api/test_calls.py", "test_dial_blocks_premium_destination"): (
        {"+78091234567"},
        "the premium prefix is the rejection input",
    ),
    ("tests/api/test_calls.py", "test_demo_call_blocks_non_ru_country"): (
        {
            "+972541234567",
            "+491701234567",
            "+14155551234",
            "+447400123456",
            "+881623432333",
            "+88224001234",
            "+380441234567",
        },
        "each unsupported country is the rejection input",
    ),
    ("tests/api/test_calls.py", "test_demo_call_blocks_ru_premium_prefixes"): (
        {"+78031234567", "+78041234567", "+78091234567"},
        "each premium prefix is the rejection input",
    ),
    ("tests/api/test_calls.py", "test_demo_call_allows_ru_toll_free_800"): (
        {"+78001234567"},
        "the allowed toll-free prefix is under test; dial enqueue is faked",
    ),
    ("tests/api/test_calls.py", "test_demo_call_bot_trap_silently_drops_for_blocked_country"): (
        {"+972541234567"},
        "the honeypot must reject before country validation",
    ),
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


def dial_test_numbers() -> set[tuple[str, str, str]]:
    found = set()
    for module in DIAL_TEST_MODULES:
        tree = ast.parse((BACKEND / module).read_text(encoding="utf-8"))
        for owner in tree.body:
            name = owner.name if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)) else "<module>"
            for node in ast.walk(owner):
                if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                    continue
                numbers = PLUS_NUMBER.findall(node.value)
                remainder = PLUS_NUMBER.sub("", node.value)
                numbers += written_numbers(remainder) + DICTATED.findall(spoken_digits(remainder))
                found.update((module, name, normalize_to_e164(number)) for number in numbers)
    return found


def test_every_phone_number_a_model_can_read_or_say_reaches_nobody():
    routable = [
        f"{module} {number} -> {normalize_to_e164(number)}"
        for module, number in phone_numbers()
        if dials_a_stranger(number) and module not in TARIFF_PREFIX_SAMPLES
    ]
    routable.extend(
        f"{module}:{owner} {number}"
        for module, owner, number in sorted(dial_test_numbers())
        if dials_a_stranger(number) and number not in DESTINATION_PREFIX_SAMPLES.get((module, owner), (set(), ""))[0]
    )

    assert routable == []


async def test_shared_number_factory_returns_a_reserved_number(test_phone_number, create_call):
    assert not dials_a_stranger(test_phone_number.phone_number)
    call = await create_call()
    assert not dials_a_stranger(call.called_number)
    assert not dials_a_stranger(call.outgoing_number)


def test_the_guard_can_see_the_numbers_it_claims_to_check():
    assert len(phone_numbers()) >= 40
    assert {module for module, _, _ in dial_test_numbers()} == set(DIAL_TEST_MODULES)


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


def test_destination_prefix_exemptions_are_exact_and_used():
    found = dial_test_numbers()
    assert all(reason for _, reason in DESTINATION_PREFIX_SAMPLES.values())
    unused = [
        (module, owner, number)
        for (module, owner), (numbers, _) in DESTINATION_PREFIX_SAMPLES.items()
        for number in numbers
        if (module, owner, number) not in found
    ]
    assert unused == []
