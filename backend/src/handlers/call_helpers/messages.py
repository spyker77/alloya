import re
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import islice
from uuid import UUID

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageKindEnum, SpeakerEnum, TranscriptScopeEnum, TurnPlacementEnum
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
    interrupted: bool = False


def last_caller_sequence(messages: list[MessageInput]) -> int | None:
    return next(
        (index for index in range(len(messages) - 1, -1, -1) if messages[index].speaker is SpeakerEnum.CALLER),
        None,
    )


def is_meaningful_transcript(text: str) -> bool:
    return any(c.isalnum() for c in text)


def speech_text(content: str, interrupted: bool) -> str:
    if not interrupted:
        return content
    if not content:
        return "[Реплика прервана, текст не распознан]"
    return f"{content} [Реплика прервана]"


def _echo_tokens(text: str) -> list[str]:
    return "".join(c if c.isalnum() or c.isspace() else " " for c in text.lower().replace("ё", "е")).split()


ECHO_OVERLAP_MIN_TOKENS = 3
ECHO_NUMBER_WORDS = {
    word: value
    for value, forms in (
        (0, ("ноль", "нуль", "нуля")),
        (1, ("один", "одна", "одно", "одну", "одного", "одной")),
        (2, ("два", "две", "двух")),
        (3, ("три", "трех")),
        (4, ("четыре", "четырех")),
        (5, ("пять", "пяти")),
        (6, ("шесть", "шести")),
        (7, ("семь", "семи")),
        (8, ("восемь", "восьми")),
        (9, ("девять", "девяти")),
        (10, ("десять", "десяти")),
        (11, ("одиннадцать", "одиннадцати")),
        (12, ("двенадцать", "двенадцати")),
        (13, ("тринадцать", "тринадцати")),
        (14, ("четырнадцать", "четырнадцати")),
        (15, ("пятнадцать", "пятнадцати")),
        (16, ("шестнадцать", "шестнадцати")),
        (17, ("семнадцать", "семнадцати")),
        (18, ("восемнадцать", "восемнадцати")),
        (19, ("девятнадцать", "девятнадцати")),
        (20, ("двадцать", "двадцати")),
        (30, ("тридцать", "тридцати")),
        (40, ("сорок", "сорока")),
        (50, ("пятьдесят", "пятидесяти")),
        (60, ("шестьдесят", "шестидесяти")),
        (70, ("семьдесят", "семидесяти")),
        (80, ("восемьдесят", "восьмидесяти")),
        (90, ("девяносто", "девяноста")),
        (100, ("сто", "ста")),
        (200, ("двести", "двухсот")),
        (300, ("триста", "трехсот")),
        (400, ("четыреста", "четырехсот")),
        (500, ("пятьсот", "пятисот")),
        (600, ("шестьсот", "шестисот")),
        (700, ("семьсот", "семисот")),
        (800, ("восемьсот", "восьмисот")),
        (900, ("девятьсот", "девятисот")),
    )
    for word in forms
}
ECHO_NUMBER_SCALES = {
    word: value
    for value, forms in (
        (1000, ("тысяча", "тысячи", "тысяч", "тысячу")),
        (1000000, ("миллион", "миллиона", "миллионов")),
        (1000000000, ("миллиард", "миллиарда", "миллиардов")),
    )
    for word in forms
}


def _echo_number(words: list[str], start: int) -> tuple[int, int]:
    total = group = 0
    limit = 1000
    scale_limit = 1000000000000
    end = start
    while end < len(words):
        value = ECHO_NUMBER_WORDS.get(words[end])
        scale = ECHO_NUMBER_SCALES.get(words[end])
        if value is not None and value < limit:
            if value == 0:
                if end == start:
                    return 0, end + 1
                break
            group += value
            limit = 100 if value >= 100 else 10 if value >= 20 else 1
        elif scale is not None and scale < scale_limit and (group or end == start):
            total += (group or 1) * scale
            group = 0
            limit = 1000
            scale_limit = scale
        else:
            break
        end += 1
    return total + group, end


def _numeric_echo_tokens(text: str) -> list[str]:
    words = "".join(c if c.isalnum() or c.isspace() else f" {c} " for c in text.lower().replace("ё", "е")).split()
    tokens: list[str] = []
    index = 0
    while index < len(words):
        value, end = _echo_number(words, index)
        if end > index:
            tokens.append(str(value))
            index = end
        else:
            if words[index].isalnum():
                tokens.append(words[index])
            index += 1
    return tokens


def is_self_echo(transcript: str, spoken: str | None) -> bool:
    if not spoken:
        return False
    heard = _echo_tokens(transcript)
    ours = _echo_tokens(spoken)
    return bool(heard) and (heard == ours or (len(heard) >= ECHO_OVERLAP_MIN_TOKENS and ours[: len(heard)] == heard))


def echoes_our_words(transcript: str, spoken: str | None) -> bool:
    if not spoken:
        return False
    heard = _echo_tokens(transcript)
    if len(heard) < ECHO_OVERLAP_MIN_TOKENS:
        return False
    ours = _echo_tokens(spoken)
    if any(ours[start : start + len(heard)] == heard for start in range(len(ours) - len(heard) + 1)):
        return True
    heard = _numeric_echo_tokens(transcript)
    if len(heard) < ECHO_OVERLAP_MIN_TOKENS:
        return False
    ours = _numeric_echo_tokens(spoken)
    return any(ours[start : start + len(heard)] == heard for start in range(len(ours) - len(heard) + 1))


REVISION_TOKEN_RE = re.compile(r"\w+")
TRANSCRIPT_SEPARATOR_RE = re.compile(r"^[\s.,!?;:…]*\s+")
TRANSCRIPT_TOKENS_PER_EDIT = 8
TRANSCRIPT_MAX_EDITS = 8
MAX_TRANSCRIPT_CHARS = 131072
MAX_TRANSCRIPT_SOURCES = 1024


@dataclass(frozen=True)
class TranscriptDelta:
    text: str
    ambiguous: bool


@dataclass
class CallerTranscription:
    scope: TranscriptScopeEnum
    consumed: str = ""
    open_span: str = ""
    open_text: str = ""
    open_source: tuple[str, int] | None = None
    is_open: bool = False
    cumulative_seen: bool = False
    new_speech: bool = False
    speech_bound: bool = False
    closed_sources: deque[tuple[str, int]] = field(default_factory=lambda: deque(maxlen=MAX_TRANSCRIPT_SOURCES))

    def close(self) -> None:
        if self.open_source is not None and self.open_source not in self.closed_sources:
            self.closed_sources.append(self.open_source)
        self.is_open = False

    def settle(self) -> None:
        self.consumed = self.open_span
        self.speech_bound = False
        self.close()

    def speech_started(self) -> None:
        self.settle()
        self.new_speech = True
        self.speech_bound = True

    def revises_a_closed_item(self, source: tuple[str, int] | None) -> bool:
        return source is not None and source != self.open_source and source in self.closed_sources

    def reconcile(self, content: str, source: tuple[str, int] | None) -> TranscriptDelta:
        if len(content) > MAX_TRANSCRIPT_CHARS:
            return TranscriptDelta("", True)
        if self.revises_a_closed_item(source):
            return TranscriptDelta("", False)
        if self.scope is TranscriptScopeEnum.ITEM:
            if source is not None and source == self.open_source and not self.is_open:
                return TranscriptDelta("", False)
            return TranscriptDelta(content, False)
        if self.scope is not TranscriptScopeEnum.CUMULATIVE:
            raise ValueError(self.scope)
        delta = caller_transcript_delta(self.consumed, content)
        if (
            self.new_speech
            and source not in self.closed_sources
            and (not delta.text or (not self.cumulative_seen and revises_open_transcript(self.consumed, content)))
        ):
            return TranscriptDelta(content, self.cumulative_seen)
        if self.cumulative_seen and self.consumed and delta.text == content:
            return TranscriptDelta(content, not self.new_speech)
        return delta

    def repeats_the_span(self, content: str) -> bool:
        words = _revision_tokens(content)
        return bool(words) and words == _revision_tokens(self.open_span)

    def reissues_the_span(self, content: str) -> bool:
        return self.scope is TranscriptScopeEnum.CUMULATIVE and self.repeats_the_span(content)

    def extends_open_span(self, content: str, source: tuple[str, int] | None) -> bool:
        return (
            content != self.open_text
            and self.placement(content, source) is TurnPlacementEnum.OPEN_TURN
            and revises_transcript(self.open_text, content)
        )

    def placement(self, content: str, source: tuple[str, int] | None) -> TurnPlacementEnum:
        if not self.is_open:
            return TurnPlacementEnum.NEW_TURN
        if source is not None and source == self.open_source:
            return TurnPlacementEnum.OPEN_TURN
        if (
            self.scope is TranscriptScopeEnum.CUMULATIVE
            and source is not None
            and self.open_source is not None
            and source[1] == self.open_source[1]
            and (
                self.speech_bound
                or revises_transcript(self.open_text, content)
                or revises_open_transcript(self.open_text, content)
            )
        ):
            return TurnPlacementEnum.OPEN_TURN
        return TurnPlacementEnum.NEW_TURN

    def accept(self, raw: str, content: str, source: tuple[str, int] | None) -> None:
        if self.scope is TranscriptScopeEnum.CUMULATIVE and self.new_speech and raw == content:
            self.consumed = ""
            self.cumulative_seen = False
        if source != self.open_source:
            self.close()
        self.cumulative_seen = self.cumulative_seen or raw != content
        self.open_span = raw
        self.open_text = content
        self.open_source = source
        self.is_open = True
        self.new_speech = False

    def reject(self, raw: str) -> None:
        self.open_span = raw if len(raw) <= MAX_TRANSCRIPT_CHARS else ""
        self.cumulative_seen = False
        self.new_speech = False
        self.settle()


def _revision_tokens(text: str) -> list[str]:
    return REVISION_TOKEN_RE.findall(text.casefold().replace("ё", "е"))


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


def _transcript_edit_costs(previous: list[str], current: list[str], budget: int) -> dict[int, int]:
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
            return {}
    return row


def _consumed_prefix_end(previous: list[str], current: list[str], budget: int) -> tuple[int, bool]:
    common = 0
    for before, after in zip(previous, current, strict=False):
        if before != after:
            break
        common += 1
    if common == len(previous) or common == len(current):
        return common, False
    if not budget:
        return 0, False

    row = _transcript_edit_costs(previous[common:], current[common:], budget)
    if not row:
        return 0, False
    cost, end = min((cost, end) for end, cost in row.items())
    if cost > budget:
        return 0, False
    return common + end, sum(value == cost for value in row.values()) > 1


def revises_open_transcript(previous: str, current: str) -> bool:
    before = _revision_tokens(previous)
    after = _revision_tokens(current)
    budget = min(TRANSCRIPT_MAX_EDITS, len(before) // TRANSCRIPT_TOKENS_PER_EDIT)
    if not budget or abs(len(before) - len(after)) > budget:
        return False
    return _transcript_edit_costs(before, after, budget).get(len(after), budget + 1) <= budget


def caller_transcript_delta(consumed: str, content: str) -> TranscriptDelta:
    if len(consumed) > MAX_TRANSCRIPT_CHARS or len(content) > MAX_TRANSCRIPT_CHARS:
        return TranscriptDelta("", True)
    if not consumed:
        return TranscriptDelta(content, False)
    previous = _revision_tokens(consumed)
    if not previous:
        return TranscriptDelta(content, False)
    budget = min(TRANSCRIPT_MAX_EDITS, len(previous) // TRANSCRIPT_TOKENS_PER_EDIT)
    words = list(islice(REVISION_TOKEN_RE.finditer(content), len(previous) + budget + 1))
    current = [word.group().casefold().replace("ё", "е") for word in words]
    end, ambiguous = _consumed_prefix_end(previous, current, budget)
    if not end:
        return TranscriptDelta(content, ambiguous)
    if end == len(words):
        return TranscriptDelta("", ambiguous)
    return TranscriptDelta(TRANSCRIPT_SEPARATOR_RE.sub("", content[words[end - 1].end() :], count=1).strip(), ambiguous)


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
