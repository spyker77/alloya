from datetime import UTC, datetime

import pytest
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from src.ai.agents.callback_extract_agent import (
    CallbackDeps,
    ExtractedCallback,
    callback_extract_agent,
    callback_prompt,
)
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput


@pytest.mark.parametrize("sources", [(2,), (0, 2), (1, 2), (0, 0)])
async def test_callback_source_validation_uses_only_the_existing_output_retry(sources):
    transcript = (
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в 15:00 на этот номер"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Перезвонить завтра в 15:00 на этот номер?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Да, всё верно"),
    )
    requests = []

    def respond(messages, info):
        index = len(requests)
        requests.append(messages)
        output = ExtractedCallback(
            request_turn=sources[index],
            request_state=CallbackRequestEnum.CONFIRMED,
            datetime_iso="2026-10-10T15:00:00",
            destination=CallbackDestinationEnum.CURRENT_LINE,
        )
        return ModelResponse([ToolCallPart(info.output_tools[0].name, output.model_dump(mode="json"))])

    with callback_extract_agent.override(model=FunctionModel(respond)):
        deps = CallbackDeps(current_time=datetime(2026, 10, 9, 10, tzinfo=UTC), transcript=transcript)
        if sources[-1] == 2:
            result = await callback_extract_agent.run(callback_prompt(transcript), deps=deps)
            assert result.output.request_turn == 2
        else:
            with pytest.raises(UnexpectedModelBehavior):
                await callback_extract_agent.run(callback_prompt(transcript), deps=deps)
    assert len(requests) == len(sources)
    feedback = [
        part
        for request in requests[-1]
        for part in request.parts
        if isinstance(part, ToolReturnPart) and part.outcome == "retried"
    ]
    assert bool(feedback) is (len(sources) == 2)
    assert all(part.content and part.retry and part.retry.cause == "model_retry" for part in feedback)
