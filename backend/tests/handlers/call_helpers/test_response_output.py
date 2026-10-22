import base64
from unittest.mock import AsyncMock

import pytest

from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.response_lifecycle import (
    CompletionFailureReasonEnum,
    CompletionStatusEnum,
    parse_completion,
)
from src.handlers.call_helpers.response_output import (
    ResponseOutput,
    TurnVerdictEnum,
    dead_turn_recovery_command,
    extract_file_citations,
    process_response_output,
    visible_response_text,
)
from src.handlers.call_helpers.turn_engine import TurnEngine


def _completed(output: list[dict], status: str | None = "completed"):
    return parse_completion({"response": {"id": "resp-test", "status": status, "output": output}})


def test_produced_real_turn():
    heard = ResponseOutput("Здравствуйте", [], False)
    assert heard.produced_real_turn(heard=True) is True
    assert heard.produced_real_turn(heard=False) is False
    assert ResponseOutput("", [], True).produced_real_turn(False) is True
    assert ResponseOutput("", [], False).produced_real_turn(False) is False


@pytest.mark.parametrize("text", ["", "Первый тариф стоит"])
@pytest.mark.parametrize("heard", [False, True])
@pytest.mark.parametrize(
    "status", [CompletionStatusEnum.CANCELLED, CompletionStatusEnum.FAILED, CompletionStatusEnum.UNKNOWN]
)
def test_provider_cancelled_speech_is_not_a_complete_answer(text, heard, status):
    out = ResponseOutput(text, [], False, status=status)

    assert out.verdict(heard) is TurnVerdictEnum.CANCELLED
    assert out.produced_real_turn(heard) is False
    assert out.answered_the_caller(heard) is False


def test_provider_cancelled_speech_does_not_undo_a_dispatched_tool():
    out = ResponseOutput("", [], True, status=CompletionStatusEnum.CANCELLED)

    assert out.produced_real_turn(True) is True
    assert out.answered_the_caller(True) is False


async def test_terminal_failures_survive_output_without_becoming_a_complete_answer(subtests):
    for status in CompletionStatusEnum:
        for reason in CompletionFailureReasonEnum:
            for heard in (False, True):
                with subtests.test(status=status, reason=reason, heard=heard):
                    dispatch = AsyncMock()
                    completion = parse_completion(
                        {
                            "response": {
                                "id": "resp_terminal_failure_1",
                                "status": status,
                                "status_details": {"reason": reason.value},
                                "output": [{"content": [{"type": "output_audio", "transcript": "Первый тариф стоит"}]}],
                            }
                        }
                    )
                    out = await process_response_output(completion, dispatch)
                    assert out.failure is (reason if status is CompletionStatusEnum.FAILED else None)
                    assert completion.usage == {}
                    assert out.text == "Первый тариф стоит"
                    if status is CompletionStatusEnum.FAILED:
                        assert out.verdict(heard) is TurnVerdictEnum.TERMINAL_FAILURE
                        assert out.speech_cut and not out.answered_the_caller(heard)
                        assert not out.produced_real_turn(heard)
                    dispatch.assert_not_awaited()


@pytest.mark.parametrize("status", list(CompletionStatusEnum))
@pytest.mark.parametrize("nested", [False, True])
async def test_only_a_completed_generation_can_dispatch_a_new_tool(status, nested):
    call = {"type": "function_call", "name": "create_booking", "call_id": "call_51fe", "arguments": "{}"}
    output = [{"content": [call]}] if nested else [call]
    dispatch = AsyncMock()

    out = await process_response_output(_completed(output, status), dispatch)

    admitted = status is CompletionStatusEnum.COMPLETED and not nested
    assert dispatch.await_count == int(admitted)
    assert out.dispatched_tool is admitted
    assert out.status is status
    if admitted:
        dispatch.assert_awaited_once_with(call)


def test_dead_turn_recovery_requests_the_same_native_generator():
    assert dead_turn_recovery_command() == {"type": "response.create"}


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


async def test_process_dispatches_structured_tool_call():
    dispatch = AsyncMock()
    call = {"type": "function_call", "name": "lookup_slots", "call_id": "call_slots_1", "arguments": "{}"}

    out = await process_response_output(_completed([call]), dispatch)

    dispatch.assert_awaited_once_with(call)
    assert out.dispatched_tool is True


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

    out = await process_response_output(_completed(output), dispatch)

    assert out.text == "Здравствуйте чем помочь"
    assert out.citations == []
    dispatch.assert_not_called()


@pytest.mark.parametrize("name", ["yclients_book_appointment", "yclients_search_services"])
async def test_message_text_is_not_a_tool_dispatch_channel(name):
    dispatch = AsyncMock()
    text = f'{{"name":"{name}","arguments":{{}}}}'
    out = await process_response_output(
        _completed([{"type": "message", "content": [{"type": "output_text", "text": text}]}]),
        dispatch,
    )

    assert out.text == text
    assert out.status is CompletionStatusEnum.COMPLETED
    assert not out.dispatched_tool
    dispatch.assert_not_awaited()


@pytest.mark.parametrize(
    "machinery",
    ["<tool_result>цена 4500</tool_result>", "`<TOOL_RESULT>`цена 4500`</TOOL_RESULT>`", '{"price":4500}'],
)
def test_interrupted_recognition_keeps_only_the_prefix_before_fabricated_evidence(machinery):
    assert (
        visible_response_text(f"Сейчас уточню. {machinery} Стоимость — 4500 рублей.", frozenset()) == "Сейчас уточню."
    )


@pytest.mark.parametrize("text", ["Да.", "Стоимость 1500 рублей.", "Пишите на alloya.ru"])
def test_interrupted_recognition_preserves_plain_speech(text):
    assert visible_response_text(text, frozenset()) == text


def test_interruption_does_not_leak_into_the_next_turn():
    engine = TurnEngine(ConversationClock().now)
    engine.on_audio_delta("item-1", base64.b64encode(b"\x00" * 16000).decode())
    assert engine.was_interrupted() is False

    engine.on_speech_started()
    assert engine.was_interrupted() is True
    engine.on_response_done()
    assert engine.was_interrupted() is False


@pytest.mark.parametrize(
    ("status_incomplete", "text", "heard", "want"),
    [
        (True, "", False, TurnVerdictEnum.EMPTY),
        (False, "Я за", True, TurnVerdictEnum.COMPLETE),
        (False, "Стрижка стоит 2 500 рублей.", True, TurnVerdictEnum.COMPLETE),
        (False, "да", True, TurnVerdictEnum.COMPLETE),
        (False, "Нет", True, TurnVerdictEnum.COMPLETE),
        (False, "Москва", True, TurnVerdictEnum.COMPLETE),
        (False, "Работаем до 21:00", True, TurnVerdictEnum.COMPLETE),
        (False, "У нас", True, TurnVerdictEnum.COMPLETE),
        (False, "Стрижка стоит 2 500 рублей", True, TurnVerdictEnum.COMPLETE),
        (False, "Слово «за»", True, TurnVerdictEnum.COMPLETE),
        (False, "", False, TurnVerdictEnum.EMPTY),
    ],
)
def test_the_turn_verdict_table(status_incomplete, text, heard, want):
    out = ResponseOutput(
        text=text,
        citations=[],
        dispatched_tool=False,
        status=CompletionStatusEnum.INCOMPLETE if status_incomplete else CompletionStatusEnum.COMPLETED,
    )

    assert out.verdict(heard) is want
