from dataclasses import dataclass
from enum import StrEnum

from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.response_output import TurnVerdictEnum

MAX_CANCELLED_REDRIVES = 2


class TickActionEnum(StrEnum):
    WAIT = "wait"
    SETTLE = "settle"
    ESCALATE_ROUTING = "escalate_routing"
    FILLER = "filler"
    REMEDY = "remedy"
    ESCALATE = "escalate"


QUIET_ACTIONS = frozenset(
    {
        TickActionEnum.FILLER,
        TickActionEnum.REMEDY,
        TickActionEnum.ESCALATE,
    }
)


class CompletionActionEnum(StrEnum):
    NONE = "none"
    REDRIVE_ROUTE = "redrive_route"
    CONTINUE_TRUNCATED = "continue_truncated"
    REDRIVE_CANCELLED = "redrive_cancelled"
    ESCALATE = "escalate"
    ESCALATE_FABRICATED = "escalate_fabricated"
    REPROMPT = "reprompt"
    TERMINATE = "terminate"


REMEDY_ACTIONS = frozenset(
    {
        CompletionActionEnum.REDRIVE_ROUTE,
        CompletionActionEnum.ESCALATE_FABRICATED,
        CompletionActionEnum.REPROMPT,
    }
)


class TruncationActionEnum(StrEnum):
    NONE = "none"
    CONTINUE = "continue"
    ESCALATE = "escalate"


@dataclass(frozen=True, slots=True)
class TickContext:
    now: float
    quiet_deadline: float
    routing_deadline: float
    last_audio_out: float
    last_provider_event: float
    last_response_request: float
    self_speaking: bool
    session_live: bool
    busy: bool
    routing_pending: bool
    tool_in_flight: bool


@dataclass(frozen=True, slots=True)
class CompletionContext:
    now: float
    verdict: TurnVerdictEnum
    produced: bool
    caller_turn: int
    suppressed: bool
    route_repaired: bool
    caller_engaged: bool
    side_acted: bool
    response_in_flight: bool
    tool_in_flight: bool


def quiet_since(owed_since: float, ctx: TickContext) -> float:
    return max(owed_since, ctx.last_provider_event, ctx.last_response_request)


@dataclass(slots=True)
class ResponseDebt:
    owed_since: float = 0.0
    remedy_attempted: bool = False
    cancelled_redrives: int = 0
    answered_turn: int = -1
    truncation_remedied: bool = False
    continuation_expected: bool = False
    reconnects: int = 0

    @property
    def owed(self) -> bool:
        return bool(self.owed_since)

    @property
    def can_redrive_cancelled(self) -> bool:
        return self.cancelled_redrives < MAX_CANCELLED_REDRIVES

    @property
    def can_reconnect(self) -> bool:
        return self.reconnects < LIMITS.MAX_CONSECUTIVE_RECONNECTS

    def owe_caller(self, now: float) -> None:
        self._arm(now)
        self.truncation_remedied = False

    def owe_remedy(self, now: float) -> None:
        self._arm(now)

    def _arm(self, now: float) -> None:
        self.owed_since = now
        self.cancelled_redrives = 0
        self.remedy_attempted = False

    def settle(self) -> None:
        self.owed_since = 0.0

    def resume_wait(self, now: float) -> None:
        if not self.owed:
            self.owed_since = now

    def reopen(self, caller_turn: int, now: float) -> None:
        if self.answered_turn == caller_turn:
            self.answered_turn = -1
            self.owe_caller(now)

    def take_remedy(self) -> bool:
        if self.remedy_attempted:
            return False
        self.remedy_attempted = True
        return True

    def take_cancelled_redrive(self) -> int:
        self.cancelled_redrives += 1
        return self.cancelled_redrives

    def note_reconnect(self) -> int:
        self.reconnects += 1
        return self.reconnects

    def note_produced(self) -> None:
        self.reconnects = 0

    def snapshot(self) -> dict[str, object]:
        return {
            "remedy_attempted": self.remedy_attempted,
            "answered_turn": self.answered_turn,
            "reconnects": self.reconnects,
        }

    def decide_on_tick(self, ctx: TickContext) -> TickActionEnum:
        if not self.owed:
            return TickActionEnum.WAIT
        if ctx.last_audio_out >= self.owed_since or ctx.self_speaking or not ctx.session_live:
            self.settle()
            return TickActionEnum.SETTLE
        if ctx.busy:
            return TickActionEnum.WAIT
        owed_for = ctx.now - self.owed_since
        if ctx.routing_pending:
            if owed_for < ctx.routing_deadline:
                return TickActionEnum.WAIT
            return TickActionEnum.ESCALATE_ROUTING
        if ctx.now - quiet_since(self.owed_since, ctx) < ctx.quiet_deadline:
            return TickActionEnum.WAIT
        if ctx.tool_in_flight:
            self.settle()
            return TickActionEnum.FILLER
        if self.take_remedy():
            return TickActionEnum.REMEDY
        self.settle()
        return TickActionEnum.ESCALATE

    def decide_on_completion(self, ctx: CompletionContext) -> CompletionActionEnum:
        if ctx.suppressed:
            return CompletionActionEnum.NONE
        answered = self.answered_turn == ctx.caller_turn
        if ctx.verdict is TurnVerdictEnum.DEADLINE_EXHAUSTED:
            if ctx.caller_engaged or (answered and not self.continuation_expected):
                return CompletionActionEnum.NONE
            self.settle()
            return CompletionActionEnum.TERMINATE
        if ctx.route_repaired:
            if answered or ctx.produced or self.remedy_attempted:
                return CompletionActionEnum.NONE
            self.remedy_attempted = True
            return CompletionActionEnum.REDRIVE_ROUTE
        if ctx.verdict is TurnVerdictEnum.TRUNCATED:
            return CompletionActionEnum.CONTINUE_TRUNCATED
        if ctx.produced:
            return CompletionActionEnum.NONE
        if ctx.verdict is TurnVerdictEnum.CANCELLED:
            if ctx.caller_engaged or (answered and not self.continuation_expected):
                return CompletionActionEnum.NONE
            if self.can_redrive_cancelled:
                self.take_cancelled_redrive()
                return CompletionActionEnum.REDRIVE_CANCELLED
        if answered:
            return CompletionActionEnum.NONE
        if self.remedy_attempted:
            if ctx.side_acted or ctx.response_in_flight or ctx.tool_in_flight:
                return CompletionActionEnum.NONE
            self.settle()
            return CompletionActionEnum.ESCALATE
        if ctx.verdict is TurnVerdictEnum.FABRICATED:
            self.remedy_attempted = True
            return CompletionActionEnum.ESCALATE_FABRICATED
        if ctx.side_acted:
            self.remedy_attempted = True
            return CompletionActionEnum.NONE
        if ctx.response_in_flight:
            return CompletionActionEnum.NONE
        self.remedy_attempted = True
        return CompletionActionEnum.REPROMPT

    def decide_on_truncation(self) -> TruncationActionEnum:
        if self.continuation_expected:
            self.truncation_remedied = True
            return TruncationActionEnum.NONE
        if self.truncation_remedied:
            return TruncationActionEnum.ESCALATE
        self.truncation_remedied = True
        self.continuation_expected = True
        self.answered_turn = -1
        return TruncationActionEnum.CONTINUE
