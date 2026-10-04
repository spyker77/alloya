from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

import orjson

from src.ai.prompt_assembler import fence_tool_result
from src.enums.telephony import MessageKindEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput, speech_text
from src.handlers.call_helpers.provider import StandingWhisper
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.schemas.call import ActionOutcome

PLATFORM_SPEECH_SOURCE = "Служебное сообщение платформы, уже произнесено собеседнику"
PEER_SPEECH_SOURCE = "Ранее в этом звонке ответил другой специалист"
TOOL_EVIDENCE_BYTES = 32768


@dataclass(frozen=True)
class ConversationParticipant:
    identity: UUID | None
    name: str


@dataclass(frozen=True, slots=True)
class SpokenAttribution:
    generation: int
    purpose: ResponsePurposeEnum


@dataclass(frozen=True, slots=True)
class AnchoredItems:
    after_rows: int
    items: tuple[dict, ...]


def recorded_outcome(row: MessageInput) -> ActionOutcome | None:
    outcome = row.action_outcome
    if outcome is None or isinstance(outcome, ActionOutcome):
        return outcome
    return ActionOutcome.model_validate(outcome)


def anchored_tool_names(items: Sequence[dict]) -> set[str]:
    return {item["name"] for item in items if item.get("type") == "function_call"}


def chat_messages(items: Sequence[dict]) -> list[dict]:
    messages = []
    for item in items:
        match item:
            case {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}:
                call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
                if messages and messages[-1].get("tool_calls"):
                    messages[-1]["tool_calls"].append(call)
                else:
                    messages.append({"role": "assistant", "tool_calls": [call]})
            case {"type": "function_call_output", "call_id": call_id, "output": output}:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": output})
            case {"role": role, "content": content} if role in {"user", "assistant", "developer"}:
                messages.append({"role": "system" if role == "developer" else role, "content": content})
            case _:
                raise ValueError("Unsupported conversation item")
    return messages


@dataclass
class ConversationContext:
    participants: dict[int, ConversationParticipant] = field(default_factory=dict)
    attributions: dict[int, SpokenAttribution] = field(default_factory=dict)
    tool_results: dict[int, str] = field(default_factory=dict)

    def remember_tool_result(self, sequence: int, result: str) -> None:
        if len(orjson.dumps(fence_tool_result(result))) > TOOL_EVIDENCE_BYTES:
            self.tool_results.pop(sequence, None)
            return
        self.tool_results[sequence] = result
        while (
            self.tool_results
            and sum(len(orjson.dumps(fence_tool_result(value))) for value in self.tool_results.values())
            > TOOL_EVIDENCE_BYTES
        ):
            del self.tool_results[next(iter(self.tool_results))]

    def project(
        self,
        rows: Sequence[MessageInput],
        whispers: Sequence[StandingWhisper],
        generation: int,
        anchored: Sequence[AnchoredItems],
    ) -> list[dict]:
        due = sorted(
            [
                *(
                    AnchoredItems(whisper.after_rows, ({"role": "developer", "content": whisper.text},))
                    for whisper in whispers
                ),
                *anchored,
            ],
            key=lambda entry: entry.after_rows,
        )
        exchanged = {entry.after_rows: anchored_tool_names(entry.items) for entry in anchored}
        inputs: list[dict] = []
        for index, row in enumerate(rows):
            while due and due[0].after_rows <= index:
                inputs.extend(due.pop(0).items)
            if row.kind is MessageKindEnum.SPEECH and row.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT):
                if row.content or row.interrupted:
                    inputs.append(self.spoken_item(index, row, generation))
            elif row.kind is MessageKindEnum.WHISPER and row.speaker is SpeakerEnum.SYSTEM:
                inputs.append({"role": "developer", "content": row.content})
            elif (outcome := recorded_outcome(row)) is not None and outcome.tool_name not in exchanged.get(
                index + 1, set()
            ):
                call_id = f"receipt_{index}"
                inputs.extend(
                    [
                        {"type": "function_call", "call_id": call_id, "name": outcome.tool_name, "arguments": "{}"},
                        {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": orjson.dumps(
                                {
                                    "receipt": outcome.model_dump(mode="json"),
                                    "result": fence_tool_result(result)
                                    if (result := self.tool_results.get(index))
                                    else None,
                                }
                            ).decode(),
                        },
                    ]
                )
        for entry in due:
            inputs.extend(entry.items)
        return inputs

    def spoken_item(self, index: int, row: MessageInput, generation: int) -> dict:
        text = speech_text(row.content, row.interrupted)
        if row.speaker is SpeakerEnum.CALLER:
            return {"role": "user", "content": text}
        attribution = self.attributions.get(index)
        if attribution is None:
            return {"role": "assistant", "content": text}
        if attribution.purpose is ResponsePurposeEnum.CONTROL:
            return {"role": "user", "content": orjson.dumps({"source": PLATFORM_SPEECH_SOURCE, "text": text}).decode()}
        speaker = self.participants.get(attribution.generation)
        current = self.participants.get(generation)
        if attribution.generation == generation or (
            speaker is not None
            and current is not None
            and speaker.identity is not None
            and speaker.identity == current.identity
        ):
            return {"role": "assistant", "content": text}
        payload = {"source": PEER_SPEECH_SOURCE, "speaker": speaker.name if speaker is not None else "", "text": text}
        return {"role": "user", "content": orjson.dumps(payload).decode()}
