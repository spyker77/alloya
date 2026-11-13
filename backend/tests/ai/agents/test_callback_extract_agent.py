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
        wire = {**output.model_dump(mode="json"), "request_state": {"accepted_time": "завтра в 15:00"}}
        return ModelResponse([ToolCallPart(info.output_tools[0].name, wire)])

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
    assert all(
        part.content and part.retry and part.retry.cause in {"model_retry", "validation_error"} for part in feedback
    )


@pytest.mark.parametrize(
    ("state", "line", "interrupted"),
    [
        ("confirmed", "Последние цифры восемьдесят семь, верно?", False),
        ({"accepted_time": "в ближайшие минуты"}, "Последние цифры восемьдесят семь, верно?", False),
        ({"accepted_time": "завтра в пять"}, "Последние цифры восемьдесят семь, верно?", False),
        ({"accepted_time": "в ближайшие минуты"}, "Перезвонить в ближайшие минуты?", True),
    ],
)
async def test_number_acknowledgment_cannot_borrow_callback_time(state, line, interrupted):
    transcript = (
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Перезвонить завтра в пять?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Нет, в ближайшие минуты на другой номер"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content=line, interrupted=interrupted),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Да, верно"),
    )

    def respond(messages, info):
        return ModelResponse(
            [
                ToolCallPart(
                    info.output_tools[0].name, {"request_turn": 3, "request_state": state, "destination": "alternate"}
                )
            ]
        )

    deps = CallbackDeps(current_time=datetime(2026, 10, 9, 10, tzinfo=UTC), transcript=transcript)
    with callback_extract_agent.override(model=FunctionModel(respond)), pytest.raises(UnexpectedModelBehavior):
        await callback_extract_agent.run(callback_prompt(transcript), deps=deps)


async def test_missing_callback_details_do_not_discard_other_terms_or_grant_consent():
    transcript = (MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в 15:00"),)
    deps = CallbackDeps(current_time=datetime(2026, 10, 9, 10, tzinfo=UTC), transcript=transcript)
    requests = []
    output = {"datetime_iso": "2026-10-10T15:00:00", "asap": False, "notes": None}

    def respond(messages, info):
        requests.append(messages)
        return ModelResponse([ToolCallPart(info.output_tools[0].name, dict(output))])

    for destination in CallbackDestinationEnum:
        for phone, supplied_time, expected_time, asap in (
            (None, "2026-10-10T15:00:00", "2026-10-10T15:00:00", False),
            ("", "2026-10-10T15:00:00", "2026-10-10T15:00:00", False),
            (" \t\n", "2026-10-10T15:00:00", "2026-10-10T15:00:00", False),
            ("80009530098", "2026-10-10T15:00:00", "2026-10-10T15:00:00", False),
            (None, "\nnull\n", None, True),
            ("null", None, None, True),
            (None, " \t\n", None, True),
            (None, "not-a-date", "not-a-date", True),
            (None, "2020-01-01T15:00:00", "2020-01-01T15:00:00", True),
        ):
            for source, state in (
                (0, CallbackRequestEnum.ACTIVE),
                (0, CallbackRequestEnum.CONFIRMED),
                (1, CallbackRequestEnum.ACTIVE),
            ):
                requests.clear()
                output.update(
                    request_turn=source,
                    request_state=state.value,
                    destination=destination.value,
                    phone=phone,
                    datetime_iso=supplied_time,
                    asap=asap,
                )

                valid = (
                    source == 0
                    and state is CallbackRequestEnum.ACTIVE
                    and (phone != "80009530098" or destination is CallbackDestinationEnum.ALTERNATE)
                )
                with callback_extract_agent.override(model=FunctionModel(respond)):
                    if valid:
                        result = await callback_extract_agent.run(callback_prompt(transcript), deps=deps)
                        assert result.output.model_dump() == {
                            "request_turn": 0,
                            "request_state": CallbackRequestEnum.ACTIVE,
                            "destination": destination,
                            "phone": phone if phone == "80009530098" else None,
                            "datetime_iso": expected_time,
                            "asap": asap,
                            "notes": None,
                        }
                        assert len(requests) == 1
                    else:
                        with pytest.raises(UnexpectedModelBehavior):
                            await callback_extract_agent.run(callback_prompt(transcript), deps=deps)
                        assert len(requests) == 2
