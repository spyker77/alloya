import re
from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from uuid import UUID

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageKindEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.constants import AUDIO
from src.integrations.base import IntegrationOutcome
from src.schemas.call import ActionOutcome


@dataclass(frozen=True)
class MessageInput:
    speaker: SpeakerEnum
    content: str
    audio_offset_ms: int | None = None
    citations: list[dict] | None = None
    kind: MessageKindEnum = MessageKindEnum.SPEECH
    turn: TurnPlacementEnum = TurnPlacementEnum.INFERRED
    action_outcome: ActionOutcome | None = None


def is_meaningful_transcript(text: str) -> bool:
    return any(c.isdigit() for c in text) or sum(c.isalpha() for c in text) >= 2


HESITATION_TOKENS = frozenset({"а", "э", "ээ", "эм", "мм", "ну", "вот", "это", "так", "и", "да", "нет", "алло", "ой"})
SEARCHABLE_QUERY_MIN_TOKENS = 3


HOLD_REQUEST_PATTERN = re.compile(
    r"секунд|подожд|минут(?:к|оч)|сейчас\s+(?:посмотрю|гляну|проверю|уточню|спрошу|найду)|не\s+вешайте|не\s+кладите",
    re.IGNORECASE,
)


def asked_to_hold(caller_text: str | None) -> bool:
    return bool(caller_text) and HOLD_REQUEST_PATTERN.search(caller_text) is not None


def worth_searching(text: str) -> bool:
    tokens = [t for t in _echo_tokens(text) if t not in HESITATION_TOKENS and (len(t) >= 2 or t.isdigit())]
    return len(tokens) >= SEARCHABLE_QUERY_MIN_TOKENS


def _echo_tokens(text: str) -> list[str]:
    return "".join(c if c.isalnum() or c.isspace() else " " for c in text.lower()).split()


def is_self_echo(transcript: str, spoken: str | None) -> bool:
    if not spoken:
        return False
    heard = _echo_tokens(transcript)
    return bool(heard) and _echo_tokens(spoken)[: len(heard)] == heard


ECHO_OVERLAP_MIN_TOKENS = 3


def echoes_our_words(transcript: str, spoken: str | None) -> bool:
    if not spoken:
        return False
    heard = _echo_tokens(transcript)
    if len(heard) < ECHO_OVERLAP_MIN_TOKENS:
        return False
    ours = _echo_tokens(spoken)
    return any(ours[start : start + len(heard)] == heard for start in range(len(ours) - len(heard) + 1))


REVISION_TOKEN_RE = re.compile(r"\w+")
TRANSCRIPT_SEPARATOR_RE = re.compile(r"^[\s.,!?;:…]*\s+")
TRANSCRIPT_TOKENS_PER_EDIT = 8
TRANSCRIPT_MAX_EDITS = 8


def _revision_tokens(text: str) -> list[str]:
    return REVISION_TOKEN_RE.findall(text.casefold())


def _is_subsequence(shorter: list[str], longer: list[str]) -> bool:
    it = iter(longer)
    return all(token in it for token in shorter)


def revises_transcript(previous: str, current: str) -> bool:
    previous_tokens = _revision_tokens(previous)
    if not previous_tokens:
        return False
    if current.startswith(previous):
        return True
    return _is_subsequence(previous_tokens, _revision_tokens(current))


class TranscriptAction(StrEnum):
    APPEND = "append"
    REPLACE = "replace"
    DROP = "drop"


def transcript_action(last_msg, speaker: SpeakerEnum, content: str) -> TranscriptAction:
    if last_msg is None or last_msg.speaker != speaker:
        return TranscriptAction.APPEND
    if content == last_msg.content:
        return TranscriptAction.DROP
    if speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT) and revises_transcript(last_msg.content, content):
        return TranscriptAction.REPLACE
    return TranscriptAction.APPEND


def revises_last_caller(last_msg, content: str) -> bool:
    return transcript_action(last_msg, SpeakerEnum.CALLER, content) is TranscriptAction.REPLACE


def caller_turn_placement(last_msg, content: str) -> TurnPlacementEnum:
    if revises_last_caller(last_msg, content):
        return TurnPlacementEnum.OPEN_TURN
    return TurnPlacementEnum.NEW_TURN


def _consumed_prefix_end(previous: list[str], current: list[str], budget: int) -> int:
    common = 0
    for before, after in zip(previous, current, strict=False):
        if before != after:
            break
        common += 1
    if common == len(previous) or common == len(current):
        return common
    if not budget:
        return 0

    previous = previous[common:]
    current = current[common:]
    outside = budget + 1
    row = {j: j for j in range(min(len(current), budget) + 1)}
    for i, token in enumerate(previous, 1):
        preceding = row
        row = {0: i} if i <= budget else {}
        for j in range(max(1, i - budget), min(len(current), i + budget) + 1):
            row[j] = min(
                preceding.get(j, outside) + 1,
                row.get(j - 1, outside) + 1,
                preceding.get(j - 1, outside) + (token != current[j - 1]),
            )
        if not row or min(row.values()) > budget:
            return 0
    cost, end = min((cost, end) for end, cost in row.items())
    return common + end if cost <= budget else 0


def caller_transcript_delta(consumed: str, content: str) -> str:
    if not consumed:
        return content
    previous = [word.replace("ё", "е") for word in _revision_tokens(consumed)]
    if not previous:
        return content
    budget = min(TRANSCRIPT_MAX_EDITS, len(previous) // TRANSCRIPT_TOKENS_PER_EDIT)
    words = list(islice(REVISION_TOKEN_RE.finditer(content), len(previous) + budget + 1))
    current = [word.group().casefold().replace("ё", "е") for word in words]
    end = _consumed_prefix_end(previous, current, budget)
    if not end:
        return content
    if end == len(words):
        return ""
    return TRANSCRIPT_SEPARATOR_RE.sub("", content[words[end - 1].end() :], count=1).strip()


def duplicates_last_caller(last_msg, content: str) -> bool:
    return last_msg is not None and last_msg.speaker == SpeakerEnum.CALLER and content == last_msg.content


def _rewind_offset(offset_ms: int | None) -> int | None:
    if offset_ms is None:
        return None
    return max(0, offset_ms - AUDIO.OFFSET_REWIND_MS)


TOOL_RESULT_PREVIEW_LIMIT = 200
ACTION_SUMMARIES = {
    IntegrationOutcomeStatusEnum.READ: "Данные получены",
    IntegrationOutcomeStatusEnum.CONFIRMED: "Действие выполнено",
    IntegrationOutcomeStatusEnum.ACCEPTED: "Запрос принят",
    IntegrationOutcomeStatusEnum.DECLINED: "Действие не выполнено",
    IntegrationOutcomeStatusEnum.UNKNOWN: "Результат не подтверждён",
    IntegrationOutcomeStatusEnum.BLOCKED: "Действие не отправлено",
    IntegrationOutcomeStatusEnum.READBACK_REQUIRED: "Нужно подтвердить данные",
}


class MessageBuilder:
    @staticmethod
    def tool_action_message(
        tool_name: str,
        outcome: IntegrationOutcome,
        audio_offset_ms: int | None,
        assistant_id: UUID | None,
        assistant_name: str,
    ) -> MessageInput:
        return MessageBuilder.action_message(
            ActionOutcome(
                assistant_id=assistant_id,
                assistant_name=assistant_name,
                tool_name=tool_name,
                outcome=outcome.status,
                summary=ACTION_SUMMARIES[outcome.status],
            ),
            audio_offset_ms,
        )

    @staticmethod
    def action_message(action_outcome: ActionOutcome, audio_offset_ms: int | None) -> MessageInput:
        return MessageInput(
            speaker=SpeakerEnum.SYSTEM,
            content=action_outcome.summary,
            kind=MessageKindEnum.ACTION,
            turn=TurnPlacementEnum.NEW_TURN,
            audio_offset_ms=audio_offset_ms,
            action_outcome=action_outcome,
        )

    @staticmethod
    def system_message(content: str, kind: MessageKindEnum = MessageKindEnum.INTERNAL) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.SYSTEM, content=content, kind=kind)

    @staticmethod
    def caller_message(
        content: str,
        audio_offset_ms: int | None = None,
        turn: TurnPlacementEnum = TurnPlacementEnum.INFERRED,
    ) -> MessageInput:
        return MessageInput(
            speaker=SpeakerEnum.CALLER,
            content=content,
            audio_offset_ms=_rewind_offset(audio_offset_ms),
            turn=turn,
        )

    @staticmethod
    def assistant_message(
        content: str,
        audio_offset_ms: int | None = None,
        citations: list[dict] | None = None,
    ) -> MessageInput:
        return MessageInput(
            speaker=SpeakerEnum.ASSISTANT,
            content=content,
            audio_offset_ms=_rewind_offset(audio_offset_ms),
            citations=citations,
        )

    @staticmethod
    def live_speech_message(
        speaker: SpeakerEnum,
        content: str,
        audio_offset_ms: int | None,
        turn: TurnPlacementEnum,
    ) -> MessageInput:
        return MessageInput(
            speaker=speaker,
            content=content,
            audio_offset_ms=audio_offset_ms,
            turn=turn,
        )

    @staticmethod
    def tool_call_message(tool_name: str, args: str | None = None) -> MessageInput:
        content = f"{tool_name} {args}" if args else tool_name
        return MessageInput(speaker=SpeakerEnum.TOOL_CALL, content=content, kind=MessageKindEnum.INTERNAL)

    @staticmethod
    def tool_result_message(tool_name: str, result: str) -> MessageInput:
        preview = result[:TOOL_RESULT_PREVIEW_LIMIT] + "..." if len(result) > TOOL_RESULT_PREVIEW_LIMIT else result
        return MessageBuilder.system_message(f"Результат инструмента {tool_name}: {preview}")

    @staticmethod
    def dtmf_input_message(digits: str) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.CALLER, content=f"[DTMF ввод: {digits}]")

    @staticmethod
    def hangup_request_message(attempt: int) -> MessageInput:
        return MessageBuilder.system_message(f"Запрошено завершение звонка ИИ (попытка {attempt})")

    @staticmethod
    def transfer_message(phone_number: str) -> MessageInput:
        return MessageBuilder.system_message(phone_number, MessageKindEnum.HANDOVER)

    @staticmethod
    def transfer_failed_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(error, MessageKindEnum.HANDOVER_FAILED)

    @staticmethod
    def call_terminated_message(call_sid: str) -> MessageInput:
        return MessageBuilder.system_message(f"Звонок {call_sid} завершён")

    @staticmethod
    def termination_error_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(f"Ошибка завершения звонка: {error}")

    @staticmethod
    def max_length_reached_message() -> MessageInput:
        return MessageBuilder.system_message("Достигнута максимальная длительность звонка, завершаем звонок")

    @staticmethod
    def emergency_failsafe_message() -> MessageInput:
        return MessageBuilder.system_message("АВАРИЯ: сработала главная страховка — принудительное завершение звонка")

    @staticmethod
    def handoff_message(assistant_name: str) -> MessageInput:
        return MessageBuilder.system_message(assistant_name, MessageKindEnum.HANDOFF)

    @staticmethod
    def whisper_message(text: str) -> MessageInput:
        return MessageBuilder.system_message(text, MessageKindEnum.WHISPER)
