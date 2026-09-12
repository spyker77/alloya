import base64
import logging
import re
from unittest.mock import AsyncMock

import pytest

from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.response_output import (
    CUT_MARKER,
    KB_DEAD_TURN_RECOVERY_INSTRUCTIONS,
    KB_GROUNDED_RECOVERY_INSTRUCTIONS,
    TOOL_GROUNDED_RECOVERY_INSTRUCTIONS,
    ResponseOutput,
    TurnVerdictEnum,
    dead_turn_recovery_command,
    extract_file_citations,
    process_response_output,
)
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.handlers.call_helpers.turn_engine import TurnEngine


def names(*tool_names: str) -> ToolClassification:
    return ToolClassification(frozenset(tool_names), frozenset(), frozenset())


def writes(*tool_names: str) -> ToolClassification:
    return ToolClassification(frozenset(tool_names), frozenset(tool_names), frozenset())


def unclassified(*tool_names: str) -> ToolClassification:
    return ToolClassification(frozenset(tool_names), frozenset(tool_names), frozenset(tool_names))


def test_committable_text_reflects_what_was_heard():
    heard = ResponseOutput("Здравствуйте", [], False, narrated_search=False)
    assert heard.committable_text(heard=True, interrupted=False, truncated=False) == "Здравствуйте"
    assert heard.committable_text(heard=False, interrupted=False, truncated=False) == ""
    narrated = ResponseOutput("Минутку, уточню.", [], False, narrated_search=True)
    assert narrated.committable_text(heard=True, interrupted=False, truncated=False) == "Минутку, уточню."
    assert narrated.committable_text(heard=False, interrupted=False, truncated=False) == ""  # muted filler → not shown


def test_a_truncated_commit_carries_the_cut_marker():
    out = ResponseOutput("У нас три тарифа. Первый — «Росток» за", [], False, narrated_search=False)
    stamped = out.committable_text(heard=True, interrupted=False, truncated=True)
    assert stamped.endswith(CUT_MARKER)
    assert out.committable_text(heard=True, interrupted=False, truncated=False) == out.text


def test_produced_real_turn():
    heard = ResponseOutput("Здравствуйте", [], False, narrated_search=False)
    assert heard.produced_real_turn(heard=True) is True  # caller heard an answer
    assert heard.produced_real_turn(heard=False) is False
    assert ResponseOutput("", [], True, narrated_search=False).produced_real_turn(False) is True  # a real tool ran
    assert ResponseOutput("Секунду.", [], False, narrated_search=True).produced_real_turn(True) is False  # heard filler
    assert ResponseOutput("", [], False, narrated_search=False).produced_real_turn(False) is False  # nothing


def test_dead_turn_recovery_command_forbids_tools():
    cmd = dead_turn_recovery_command()
    assert cmd["type"] == "response.create"
    assert cmd["response"]["tool_choice"] == "none"  # can't re-trigger the flaky server-side tool
    assert cmd["response"]["instructions"]  # nudge to answer directly out loud


def test_every_kb_spoken_arm_forbids_narrating_the_search():
    for arm in (KB_GROUNDED_RECOVERY_INSTRUCTIONS, KB_DEAD_TURN_RECOVERY_INSTRUCTIONS):
        assert "«Я узнала»" in arm
        assert "как будто знаешь его всегда" in arm


def test_every_spoken_recovery_arm_carries_a_length_cap():
    assert "Одно-три" in KB_GROUNDED_RECOVERY_INSTRUCTIONS
    assert "Одно-три" in TOOL_GROUNDED_RECOVERY_INSTRUCTIONS
    assert "одним-тремя" in KB_DEAD_TURN_RECOVERY_INSTRUCTIONS


def test_the_tool_arm_bans_mechanical_result_openers():
    assert "«Результат:»" in TOOL_GROUNDED_RECOVERY_INSTRUCTIONS
    assert "«Система вернула»" in TOOL_GROUNDED_RECOVERY_INSTRUCTIONS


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

    out = await process_response_output(output, names("end_call"), dispatch, "completed")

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

    out = await process_response_output(output, names(), dispatch, "completed")

    assert out.text == "Здравствуйте чем помочь"
    assert out.citations == []
    dispatch.assert_not_called()


async def test_process_recovers_leaked_tool_call_from_text():
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"name":"end_call","arguments":{}}'}]}]

    out = await process_response_output(output, names("end_call"), dispatch, "completed")

    dispatch.assert_awaited_once()
    assert dispatch.await_args.args[0]["name"] == "end_call"
    assert "end_call" not in out.text  # the leaked JSON is stripped from the visible text


async def test_process_strips_leaked_file_search_without_dispatch():
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"query":"сервис аллоя возможности"}'}]}]

    out = await process_response_output(output, names("file_search"), dispatch, "completed")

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

    out = await process_response_output(output, names("file_search"), dispatch, "completed")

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

    out = await process_response_output(output, names("file_search"), dispatch, "completed")

    assert out.text == "Спасибо за обращение, всего доброго!"
    dispatch.assert_not_called()


@pytest.mark.parametrize(
    "machinery",
    ["<tool_result>цена 4500</tool_result>", "`<TOOL_RESULT>`цена 4500`</TOOL_RESULT>`", '{"price":4500}'],
)
async def test_process_preserves_only_the_prefix_before_fabricated_evidence(machinery):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": f"Сейчас уточню. {machinery} Стоимость — 4500 рублей."}]}]

    out = await process_response_output(output, names("end_call"), dispatch, "completed")

    assert out.fabricated_result is True
    assert out.text == "Сейчас уточню."
    assert out.committable_text(heard=True, interrupted=False, truncated=False) == "Сейчас уточню."
    dispatch.assert_not_awaited()


async def test_canary_warns_when_tool_name_survives(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": "Хорошо, end_call"}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        out = await process_response_output(output, names("end_call"), dispatch, "completed", log_id="T")
    assert "leaked into transcript" in caplog.text
    assert "end_call" in out.text  # detector only — recovery (the whitelist) is what would strip it
    dispatch.assert_not_called()


async def test_canary_silent_on_clean_text(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": "Здравствуйте, чем помочь?"}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        await process_response_output(output, names("end_call"), dispatch, "completed")
    assert "leaked into transcript" not in caplog.text


async def test_canary_silent_when_leak_recovered(caplog):
    dispatch = AsyncMock()
    output = [{"content": [{"type": "output_text", "text": '{"name":"end_call","arguments":{}}'}]}]
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.response_output"):
        out = await process_response_output(output, names("end_call"), dispatch, "completed")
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
        out = await process_response_output(output, names(name), dispatch, "completed", log_id="net")
    survived = name in out.text
    flagged = "leaked into transcript" in caplog.text
    assert (not survived) or flagged


_GRID_OFFERED = frozenset({"end_call", "transfer_to_assistant", "file_search"})
_MACHINERY_RE = re.compile(r"<\s*/?\s*[A-Za-z]|[{}]|```|\[TOOL_CALL")
_WRAPS = {"bare": "%s", "prefix": "Минутку. %s", "suffix": "%s Готово."}

_SANITIZED = [
    ('{"name":"%s","arguments":{}}', ("end_call", "transfer_to_assistant", "file_search")),
    ("<%s>", ("end_call", "transfer_to_assistant", "file_search")),
    ('<%s query="возможности">', ("file_search", "tool_search", "поиск_по_базе")),  # query attr → any name
    ('```json\n{"name":"%s"}\n```', ("end_call", "file_search")),
]
_NAME_AGNOSTIC = [
    '{"query":"возможности сервиса"}',
    '<tool_result>{"status":"success"}</tool_result>',
]


async def _committable(leak: str) -> str:
    output = [{"content": [{"type": "output_text", "text": leak}]}]
    return (await process_response_output(output, names(*_GRID_OFFERED), AsyncMock(), "completed")).committable_text(
        heard=True,
        interrupted=False,
        truncated=False,
    )


def _machinery(text: str) -> list[str]:
    return ([text] if _MACHINERY_RE.search(text) else []) + [n for n in _GRID_OFFERED if n in text]


@pytest.mark.parametrize("wrap", list(_WRAPS))
@pytest.mark.parametrize("leak", [tmpl % n for tmpl, names in _SANITIZED for n in names])
async def test_grid_no_machinery_survives(leak, wrap):
    assert not _machinery(await _committable(_WRAPS[wrap] % leak))


@pytest.mark.parametrize("wrap", list(_WRAPS))
@pytest.mark.parametrize("leak", _NAME_AGNOSTIC)
async def test_grid_name_agnostic_leaks_sanitized(leak, wrap):
    assert not _machinery(await _committable(_WRAPS[wrap] % leak))


async def test_an_invented_name_json_envelope_is_stripped_from_speech():
    assert not _machinery(await _committable('Минутку. {"name":"tool_search","arguments":{}}'))


@pytest.mark.xfail(reason="an invented-name bare tag isn't stripped when unrecoverable", strict=True)
async def test_grid_invented_name_without_query_known_gap():
    assert not _machinery(await _committable("Минутку. <tool_search>"))


async def test_a_narrated_external_write_is_refused():
    dispatched: list[dict] = []

    async def dispatch(call: dict) -> None:
        dispatched.append(call)

    out = await process_response_output(
        [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_audio",
                        "transcript": (
                            'Записываю вас. {"name": "yclients_book_appointment", "arguments": '
                            '{"service_id": 12, "datetime": "2026-08-01T15:00:00", "phone": "+79001234567", '
                            '"fullname": "Иван"}}'
                        ),
                    }
                ],
            }
        ],
        writes("yclients_book_appointment"),
        dispatch,
        "completed",
    )

    assert dispatched == []
    assert out.dispatched_tool is False
    assert out.produced_real_turn(heard=True) is False


async def test_a_narrated_external_READ_is_still_recovered():
    dispatched: list[dict] = []

    async def dispatch(call: dict) -> None:
        dispatched.append(call)

    await process_response_output(
        [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_audio",
                        "transcript": '{"name": "yclients_search_services", "arguments": {"query": "маникюр"}}',
                    }
                ],
            }
        ],
        names("yclients_search_services"),
        dispatch,
        "completed",
    )

    assert [c["name"] for c in dispatched] == ["yclients_search_services"]


def test_a_turn_the_caller_barged_into_is_marked_not_trimmed():
    said = "Хорошо, записываю вас на маникюр в субботу"
    out = ResponseOutput(text=said, citations=[], dispatched_tool=False, narrated_search=False)

    assert out.committable_text(heard=True, interrupted=False, truncated=False) == said
    assert out.committable_text(heard=True, interrupted=True, truncated=False) == f"{said}{CUT_MARKER}"
    assert out.committable_text(heard=False, interrupted=True, truncated=False) == ""


def test_interruption_does_not_leak_into_the_next_turn():
    engine = TurnEngine(ConversationClock().now)
    engine.on_audio_delta("item-1", base64.b64encode(b"\x00" * 16000).decode())
    assert engine.was_interrupted() is False

    engine.on_speech_started()
    assert engine.was_interrupted() is True
    engine.on_response_done()
    assert engine.was_interrupted() is False


@pytest.mark.parametrize(
    ("narrated", "fabricated", "status_incomplete", "text", "heard", "interrupted", "want"),
    [
        (True, False, False, "ищу", True, False, TurnVerdictEnum.NARRATED_SEARCH),
        (False, True, False, "сейчас проверю", True, False, TurnVerdictEnum.FABRICATED),
        (False, False, True, "Первый — «Росток» за", True, False, TurnVerdictEnum.TRUNCATED),
        (False, False, False, "Третий — «Оазис» за", True, False, TurnVerdictEnum.TRUNCATED),
        (False, False, False, "Третий — «Оазис» за", True, True, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Стрижка стоит 2 500 рублей.", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "да", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Нет", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Москва", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Работаем до 21:00", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "У нас", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Стрижка стоит 2 500 рублей", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, False, "Слово «за»", True, False, TurnVerdictEnum.COMPLETE),
        (False, False, True, "да", True, False, TurnVerdictEnum.TRUNCATED),
        (False, False, False, "", False, False, TurnVerdictEnum.EMPTY),
    ],
)
def test_the_turn_verdict_table(narrated, fabricated, status_incomplete, text, heard, interrupted, want):
    out = ResponseOutput(
        text=text,
        citations=[],
        dispatched_tool=False,
        narrated_search=narrated,
        fabricated_result=fabricated,
        status_incomplete=status_incomplete,
    )

    assert out.verdict(heard, interrupted) is want
