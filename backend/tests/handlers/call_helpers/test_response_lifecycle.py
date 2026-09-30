import pytest

from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_lifecycle import (
    CancellationReasonEnum,
    CompletionStatusEnum,
    ResponseCompletion,
    ResponseStart,
    parse_completion,
    parse_start,
)

CANCELLED_BY_TURN_DETECTION = {
    "type": "response.done",
    "response": {
        "id": "resp_7",
        "status": "cancelled",
        "status_details": {"type": "cancelled", "reason": "turn_detected", "error": None},
        "output": [],
        "usage": {},
    },
}
EMPTY_COMPLETION = {"type": "response.done", "response": {"id": "resp_8", "status": "completed", "output": []}}
SPOKEN_ANSWER = {
    "type": "response.done",
    "response": {
        "id": "resp_9",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_audio", "transcript": "Стрижка стоит 2 500 рублей."}],
            }
        ],
        "usage": {"input_tokens": 12, "output_tokens": 8},
    },
}


@pytest.mark.parametrize(
    ("event", "status", "cancellation", "has_output"),
    [
        (CANCELLED_BY_TURN_DETECTION, CompletionStatusEnum.CANCELLED, CancellationReasonEnum.TURN_DETECTED, False),
        (EMPTY_COMPLETION, CompletionStatusEnum.COMPLETED, None, False),
        (SPOKEN_ANSWER, CompletionStatusEnum.COMPLETED, None, True),
        ({"response": {"status": "incomplete", "output": []}}, CompletionStatusEnum.INCOMPLETE, None, False),
        (
            {"response": {"status": "failed", "status_details": {"error": {"message": "boom"}}}},
            CompletionStatusEnum.FAILED,
            None,
            False,
        ),
        ({"response": {"status": "paused"}}, CompletionStatusEnum.UNKNOWN, None, False),
        ({"response": {}}, CompletionStatusEnum.COMPLETED, None, False),
        ({}, CompletionStatusEnum.COMPLETED, None, False),
    ],
)
def test_the_measured_completion_shapes_parse_to_one_typed_outcome(event, status, cancellation, has_output):
    completion = parse_completion(event)
    assert completion.status is status
    assert completion.cancellation is cancellation
    assert completion.has_output is has_output


def test_a_cancellation_without_a_known_reason_is_still_a_cancellation():
    completion = parse_completion({"response": {"status": "cancelled", "status_details": {"reason": "weather"}}})
    assert completion.cancellation is CancellationReasonEnum.OTHER
    client = parse_completion({"response": {"status": "cancelled", "status_details": {"reason": "client_cancelled"}}})
    assert client.cancellation is CancellationReasonEnum.CLIENT


def test_the_error_text_and_item_shapes_are_carried_for_diagnostics():
    failed = parse_completion({"response": {"status": "failed", "status_details": {"error": {"code": "E1"}}}})
    assert failed.error == "E1"
    spoken = parse_completion(SPOKEN_ANSWER)
    assert spoken.item_shapes == (("message", None, "completed"),)
    assert spoken.usage == {"input_tokens": 12, "output_tokens": 8}
    assert spoken.response_id == "resp_9"
    assert parse_completion({"response": {"output": ["junk", {"type": "message"}]}}).output == ({"type": "message"},)


@pytest.mark.parametrize("provider", [YandexRealtimeProvider(), OpenAIRealtimeProvider()])
def test_every_provider_hands_the_plane_the_same_typed_completion(provider):
    completion = provider.completion(CANCELLED_BY_TURN_DETECTION)
    assert isinstance(completion, ResponseCompletion)
    assert completion.status is CompletionStatusEnum.CANCELLED
    assert completion.cancellation is CancellationReasonEnum.TURN_DETECTED


@pytest.mark.parametrize(
    ("event", "response_id"),
    [
        ({"type": "response.created", "response": {"id": "resp_1", "status": "in_progress", "output": []}}, "resp_1"),
        ({"type": "response.created", "response": {"id": 7}}, "7"),
        ({"type": "response.created", "response": {}}, None),
        ({"type": "response.created"}, None),
    ],
)
def test_a_response_start_carries_only_the_provider_id(event, response_id):
    assert parse_start(event) == ResponseStart(response_id, None)


@pytest.mark.parametrize("provider", [YandexRealtimeProvider(), OpenAIRealtimeProvider()])
def test_every_provider_hands_the_plane_the_same_typed_start(provider):
    assert provider.start({"type": "response.created", "response": {"id": "resp_1"}}) == ResponseStart("resp_1", None)
