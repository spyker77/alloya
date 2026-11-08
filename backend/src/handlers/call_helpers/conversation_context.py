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
TOOL_REQUEST_SOURCE = "Зафиксированное обращение к инструменту"
TOOL_RECEIPT_SOURCE = "Зафиксированный результат обращения к инструменту"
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


def chat_messages(items: Sequence[dict], instructions: str) -> list[dict]:
    messages = [{"role": "system", "content": instructions}]
    for item in items:
        match item:
            case {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}:
                messages.append(
                    {
                        "role": "user",
                        "content": orjson.dumps(
                            {"source": TOOL_REQUEST_SOURCE, "call_id": call_id, "name": name, "arguments": arguments}
                        ).decode(),
                    }
                )
            case {"type": "function_call_output", "call_id": call_id, "output": output}:
                messages.append(
                    {
                        "role": "user",
                        "content": orjson.dumps(
                            {"source": TOOL_RECEIPT_SOURCE, "call_id": call_id, "result": output}
                        ).decode(),
                    }
                )
            case {"type": "tool_receipt", "receipt": receipt, "result": result}:
                messages.append(
                    {
                        "role": "user",
                        "content": orjson.dumps(
                            {"source": TOOL_RECEIPT_SOURCE, "receipt": receipt, "result": result}
                        ).decode(),
                    }
                )
            case {"role": "developer", "content": content}:
                messages.append({"role": "developer", "content": content})
            case {"role": role, "content": content} if role in {"user", "assistant"}:
                if "turn" in item:
                    content = orjson.dumps(
                        {"speaker": item["speaker"], "turn": item["turn"], "content": content}
                    ).decode()
                messages.append({"role": role, "content": content})
            case _:
                raise ValueError("Unsupported conversation item")
    return messages


@dataclass
class ConversationContext:
    participants: dict[int, ConversationParticipant] = field(default_factory=dict)
    attributions: dict[int, SpokenAttribution] = field(default_factory=dict)
    tool_results: dict[int, str] = field(default_factory=dict)
    caller_started_at: dict[int, float | None] = field(default_factory=dict)

    def remember_caller_start(self, sequence: int, started_at: float | None, revision: bool) -> None:
        if sequence in self.caller_started_at:
            if revision:
                return
            previous = self.caller_started_at[sequence]
            started_at = min(previous, started_at) if previous is not None and started_at is not None else None
        self.caller_started_at[sequence] = started_at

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
        speech_turn = 0
        for index, row in enumerate(rows):
            while due and due[0].after_rows <= index:
                inputs.extend(due.pop(0).items)
            if row.kind is MessageKindEnum.SPEECH and row.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT):
                if row.content or row.interrupted:
                    inputs.append(
                        {**self.spoken_item(index, row, generation), "turn": speech_turn, "speaker": row.speaker}
                    )
                speech_turn += 1
            elif row.kind is MessageKindEnum.WHISPER and row.speaker is SpeakerEnum.SYSTEM:
                inputs.append({"role": "developer", "content": row.content})
            elif (outcome := recorded_outcome(row)) is not None and outcome.tool_name not in exchanged.get(
                index + 1, set()
            ):
                inputs.append(
                    {
                        "type": "tool_receipt",
                        "receipt": outcome.model_dump(mode="json"),
                        "result": fence_tool_result(result) if (result := self.tool_results.get(index)) else None,
                    }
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
