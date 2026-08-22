import ast
import inspect
from pathlib import Path

import pytest

from src import services
from src.utils.phone import extracted_callback_number, normalize_to_e164

PHONE_FIELDS = frozenset({"called_number", "outgoing_number", "caller_number"})
NORMALIZER = "normalize_to_e164"


def call_constructions_storing_a_number() -> list[str]:
    root = Path(inspect.getfile(services)).resolve().parent
    offenders = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Call"):
                continue
            for kw in node.keywords:
                if kw.arg not in PHONE_FIELDS:
                    continue
                wrapped = isinstance(kw.value, ast.Call) and getattr(kw.value.func, "id", "") == NORMALIZER
                passthrough = isinstance(kw.value, ast.Attribute)
                if not (wrapped or passthrough):
                    offenders.append(f"{path.name}:{kw.value.lineno} {kw.arg}")
    return offenders


@pytest.mark.parametrize(
    "raw,expected",
    [
        # Already canonical — unchanged.
        ("+79011234567", "+79011234567"),
        ("+375291234567", "+375291234567"),  # BY, 12 digits
        # Inbound from Exolve arrives bare (no +), 7-prefixed.
        ("79011234567", "+79011234567"),
        # National trunk 8 -> country code 7.
        ("89011234567", "+79011234567"),
        ("88001234567", "+78001234567"),  # 8-800 service number
        # Punctuation / spacing stripped.
        ("+7 (901) 123-45-67", "+79011234567"),
        ("8 901 123 45 67", "+79011234567"),
        # Bare 10-digit RU number missing the country code.
        ("9011234567", "+79011234567"),
    ],
)
def test_normalizes_ru_variants(raw, expected):
    assert normalize_to_e164(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        # A leading + is trusted as international form — only punctuation is stripped, no trunk repair,
        # so real +880 (Bangladesh) / +86 (China) numbers aren't corrupted into +7.
        ("+8801711123456", "+8801711123456"),
        ("+8612345678901", "+8612345678901"),
        ("+1 (555) 000-1111", "+15550001111"),
        ("+7917012345", "+7917012345"),  # already +, 10 digits — left as written
    ],
)
def test_plus_prefixed_is_trusted(raw, expected):
    assert normalize_to_e164(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        # Belarus national trunk 8 0XX… → +375 (separable: RU/KZ never start "80").
        ("80291234567", "+375291234567"),
        ("8 029 123-45-67", "+375291234567"),
        # Kazakhstan (8 7XX…) — trunk 8 → 7, stays +7 7…, NOT corrupted to BY.
        ("87011234567", "+77011234567"),
        # 00 international access prefix → +, no national repair.
        ("00375291234567", "+375291234567"),
        ("001 202 555 0100", "+12025550100"),
        # An extension must be DROPPED, not folded into the number.
        ("7-958-555-96-11 доб. 5", "+79585559611"),
        ("+7 495 123-45-67, ext 12", "+74951234567"),
    ],
)
def test_normalizes_national_and_extensions(raw, expected):
    assert normalize_to_e164(raw) == expected


def test_idempotent():
    for raw in ["+79011234567", "89011234567", "+7 (901) 123-45-67", "9011234567", "+375291234567", "80291234567"]:
        once = normalize_to_e164(raw)
        assert normalize_to_e164(once) == once


def test_belarus_variants_collapse():
    forms = ["+375291234567", "375291234567", "80291234567", "8 029 123-45-67", "00375291234567"]
    assert len({normalize_to_e164(f) for f in forms}) == 1


@pytest.mark.parametrize("raw", ["", "   ", "sip:alice@example.com", "anonymous", "unknown"])
def test_non_numeric_passes_through(raw):
    assert normalize_to_e164(raw) == raw


def test_variants_of_same_number_collapse():
    forms = ["+79011234567", "79011234567", "89011234567", "+7 901 123-45-67", "8(901)1234567"]
    assert len({normalize_to_e164(f) for f in forms}) == 1


def test_every_stored_number_goes_through_the_normalizer():
    assert call_constructions_storing_a_number() == []


def test_the_normalizer_folds_the_shapes_a_human_actually_types():
    canonical = "+79991234567"

    assert normalize_to_e164("+7 999 123-45-67") == canonical
    assert normalize_to_e164("8 (999) 123 45 67") == canonical
    assert normalize_to_e164(canonical) == canonical


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("89535930098", "+79535930098"),
        ("восемь 953 593 00 98", "+79535930098"),
        ("+7 953 593-00-98", "+79535930098"),
        ("9535930098", "+79535930098"),
        (None, None),
        ("", None),
        ("не диктовал", None),
        ("593 00 98", None),
        ("895359300987", None),
        ("+375291234567", "+375291234567"),
        ("12345678901234567890", None),
    ],
)
def test_a_dictated_callback_number_is_normalized_or_discarded(spoken, expected):
    assert extracted_callback_number(spoken) == expected
