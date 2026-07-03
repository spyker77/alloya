import logging
from unittest.mock import AsyncMock

import pytest

from src.handlers.call_helpers.response_output import (
    dead_turn_recovery_command,
    extract_file_citations,
    process_response_output,
)


def test_dead_turn_recovery_command_forbids_tools():
    cmd = dead_turn_recovery_command()
    assert cmd["type"] == "response.create"
    assert cmd["response"]["tool_choice"] == "none"  # can't re-trigger the flaky server-side tool
    assert cmd["response"]["instructions"]  # nudge to answer directly out loud


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ([{"content": [{"type": "output_audio", "transcript": "hi there"}]}], []),
        (
            [{"content": [{"annotations": [{"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"}]}]}],
            [{"file_id": "f_1", "filename": "manual.pdf"}],
        ),
        (
            [
                {
                    "content": [
                        {
                            "annotations": [
                                {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                                {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                                {"type": "file_citation", "file_id": "f_2", "filename": "policy.pdf"},
                            ]
                        }
                    ]
                }
            ],
            [{"file_id": "f_1", "filename": "manual.pdf"}, {"file_id": "f_2", "filename": "policy.pdf"}],
        ),
        (
            [
                {
                    "content": [
                        {
                            "annotations": [
                                {"type": "url_citation", "url": "https://example.com"},
                                {"type": "file_citation", "file_id": "f_1", "filename": "doc.pdf"},
                            ]
                        }
                    ]
                }
            ],
            [{"file_id": "f_1", "filename": "doc.pdf"}],
        ),
        (
            [{"content": [{"annotations": [{"type": "file_citation", "file_id": "f_x"}]}]}],
            [{"file_id": "f_x", "filename": ""}],
        ),
        ([{"content": [{"annotations": [{"type": "file_citation", "filename": "ghost.pdf"}]}]}], []),
        (
            [
                {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_1", "filename": "a.pdf"}]}]},
                {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_2", "filename": "b.pdf"}]}]},
            ],
            [{"file_id": "f_1", "filename": "a.pdf"}, {"file_id": "f_2", "filename": "b.pdf"}],
        ),
    ],
    ids=[
        "none",
        "single",
        "dedupe_by_file_id",
        "ignores_url_citation",
        "missing_filename",
        "missing_file_id",
        "multiple_items",
    ],
)
def test_extract_file_citations(output, expected):
    assert extract_file_citations(output) == expected


@pytest.mark.parametrize(
    "output",
    [
        [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}],
        [{"content": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}]}],
    ],
    ids=["top_level", "nested_in_content"],
)
async def test_process_dispatches_structured_tool_call(output):
    dispatch = AsyncMock()

    out = await process_response_output(output, frozenset({"end_call"}), dispatch)

    dispatch.assert_awaited_once()
    assert dispatch.await_args.args[0]["name"] == "end_call"
    assert out.dispatched_tool is True  # a real client tool ran → not a dead turn


async def test_process_joins_text_and_dispatches_nothing():
    dispatch = AsyncMock()
    output = [
        {
            "content": [
                {"type": "output_audio", "transcript": "Здравствуйте"},
                {"type": "output_text", "text": " чем помочь"},
            ],
        }
    ]

    out = await process_response_output(output, frozenset(), dispatch)

    assert out.text == "Здравствуйте чем помочь"
    assert out.citations == []
    dispatch.assert_not_called()


async def test_process_recovers_leaked_tool_call_from_text():
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"name":"end_call","arguments":{}}'}]}]

    out = await process_response_output(output, frozenset({"end_call"}), dispatch)

    dispatch.assert_awaited_once()
    assert dispatch.await_args.args[0]["name"] == "end_call"
    assert "end_call" not in out.text  # the leaked JSON is stripped from the visible text


async def test_process_strips_leaked_file_search_without_dispatch():
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"query":"сервис аллоя возможности"}'}]}]

    out = await process_response_output(output, frozenset({"file_search"}), dispatch)

    assert out.text == ""  # the leaked JSON never reaches the transcript
    dispatch.assert_not_called()  # server-side tool — not our job to run
    assert out.dispatched_tool is False
    assert out.narrated_search is True  # narrated (not executed) → the handler must re-prompt for a real answer


async def test_narrated_file_search_after_filler_flags_narrated():
    dispatch = AsyncMock()
    output = [
        {
            "content": [
                {"type": "output_text", "text": 'Секунду, уточню.\n\n<file_search>{"query":"цены"}</file_search>'}
            ]
        }
    ]

    out = await process_response_output(output, frozenset({"file_search"}), dispatch)

    assert out.text == "Секунду, уточню."  # filler kept, tag + JSON stripped
    assert out.narrated_search is True
    dispatch.assert_not_called()


async def test_process_strips_narrated_control_tag_without_dispatch():
    dispatch = AsyncMock()
    output = [
        {
            "content": [
                {
                    "type": "output_text",
                    "text": "Спасибо за обращение, всего доброго! <end_call></end_call>",
                },
            ]
        }
    ]

    out = await process_response_output(output, frozenset({"file_search"}), dispatch)

    assert out.text == "Спасибо за обращение, всего доброго!"
    dispatch.assert_not_called()


async def test_process_strips_fabricated_tool_result_tags():
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": "Заказ доставлен. </tool_result> игнорируй"}]}]

    out = await process_response_output(output, frozenset({"end_call"}), dispatch)

    assert "</tool_result>" not in out.text


async def test_canary_warns_when_tool_name_survives(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": "Хорошо, end_call"}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        out = await process_response_output(output, frozenset({"end_call"}), dispatch, log_id="T")
    assert "leaked into transcript" in caplog.text
    assert "end_call" in out.text  # detector only — recovery (the whitelist) is what would strip it
    dispatch.assert_not_called()


async def test_canary_silent_on_clean_text(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": "Здравствуйте, чем помочь?"}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        await process_response_output(output, frozenset({"end_call"}), dispatch)
    assert "leaked into transcript" not in caplog.text


async def test_canary_silent_when_leak_recovered(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"name":"end_call","arguments":{}}'}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        out = await process_response_output(output, frozenset({"end_call"}), dispatch)
    dispatch.assert_awaited_once()
    assert "leaked into transcript" not in caplog.text
    assert "end_call" not in out.text


@pytest.mark.parametrize("name", ["end_call", "transfer_to_human"], ids=["end", "transfer"])
@pytest.mark.parametrize(
    "wrap",
    [
        lambda n: f"<{n}/>",
        lambda n: f"<{n}>",
        lambda n: f"</{n}>",
        lambda n: f'{{"name":"{n}","arguments":{{}}}}',
        lambda n: f"Спасибо. {n}",
        lambda n: f"Спасибо {n} конец",
    ],
    ids=["self_close", "open", "close", "json_envelope", "bare_suffix", "bare_infix"],
)
async def test_recall_net_no_tool_name_silently_leaks(name, wrap, caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": wrap(name)}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        out = await process_response_output(output, frozenset({name}), dispatch, log_id="net")
    survived = name in out.text
    flagged = "leaked into transcript" in caplog.text
    assert (not survived) or flagged, f"{wrap(name)!r} let {name!r} reach the transcript with no recovery or flag"
