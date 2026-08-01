import ast

import pytest
from scripts.detect_english_model_strings import (
    ENGLISH_PROSE,
    LEAKED_DIAGNOSTIC,
    collect_violations,
    is_english_prose,
    model_facing_modules,
    scan_file,
)

PARSED_NOT_READ = [
    "<tool_result>",
    "[TOOL_CALL_START]",
    "file_search",
    "not_available",
    "bnovo_find_booking_by_phone",
    "WAITING_FOR_TOOL_RESULT",
    "Empty text",
    "illegal command",
    "schedule_callback",
    "bank_impersonation",
    "/loyalty/iiko/customer/create_or_update",
]

ENGLISH_MODEL_PROSE = [
    "The user provided the following input via phone keypad:",
    "[SUPERVISOR INSTRUCTION — not from the caller. Apply this guidance to your next response]:",
    "is not available in web call testing.",
    "You are a helpful assistant. Answer the caller politely.",
]


def test_no_english_model_facing_strings_in_src():
    assert collect_violations() == []


def test_curated_module_list_resolves():
    modules = model_facing_modules()

    assert len(modules) >= 20
    assert all(path.exists() for path in modules)


@pytest.mark.parametrize("text", PARSED_NOT_READ)
def test_parsed_not_read_markers_are_not_flagged(text):
    assert is_english_prose(text) is False


@pytest.mark.parametrize("text", ENGLISH_MODEL_PROSE)
def test_english_prose_is_flagged(text):
    assert is_english_prose(text) is True


def test_russian_prose_is_not_flagged():
    assert is_english_prose("Скажи собеседнику, что сейчас не можешь это сделать.") is False


def test_scan_flags_english_literal_in_model_facing_module(tmp_path):
    module = tmp_path / "sample.py"
    module.write_text('PROMPT = "You are a helpful assistant and you must answer politely."\n', encoding="utf-8")

    assert scan_file(module, True) == [(1, ENGLISH_PROSE, "You are a helpful assistant and you must answer politely.")]


def test_scan_ignores_logs_raises_and_docstrings(tmp_path):
    module = tmp_path / "sample.py"
    module.write_text(
        "def f(x):\n"
        '    """Return the thing that the caller asked for."""\n'
        '    logger.warning(f"integration_config_invalid: the tool is not available for {x}")\n'
        '    raise ValueError("the requested tool is not available in this workspace")\n',
        encoding="utf-8",
    )

    assert scan_file(module, True) == []


def test_scan_flags_exception_interpolated_into_model_text(tmp_path):
    module = tmp_path / "sample.py"
    module.write_text(
        "def f():\n"
        "    try:\n"
        "        g()\n"
        "    except ValueError as e:\n"
        '        return IntegrationOutcome.declined(f"Не удалось выполнить запрос: {e}")\n',
        encoding="utf-8",
    )
    hits = scan_file(module, True)

    assert len(hits) == 1
    assert hits[0][1] == LEAKED_DIAGNOSTIC


def test_call_site_scope_only_covers_model_facing_calls(tmp_path):
    module = tmp_path / "sample.py"
    module.write_text(
        "def f():\n"
        '    audit("the operator has not confirmed this action yet")\n'
        '    return IntegrationOutcome.read("the salon has no free slots on that day")\n',
        encoding="utf-8",
    )

    assert scan_file(module, False) == [(3, ENGLISH_PROSE, "the salon has no free slots on that day")]


def test_model_facing_modules_are_parseable():
    for path in model_facing_modules():
        ast.parse(path.read_text(encoding="utf-8"))
