import pytest

from src.ai.control import CONTROL_TIMEOUT
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.response_debt import (
    MAX_CANCELLED_REDRIVES,
    CompletionActionEnum,
    CompletionContext,
    ResponseDebt,
    TickActionEnum,
    TickContext,
    TruncationActionEnum,
)
from src.handlers.call_helpers.response_output import TurnVerdictEnum
from tests.handlers._factories import make_call_handler, make_web_handler


def test_a_fresh_debt_owes_nothing():
    debt = ResponseDebt()

    assert not debt.owed
    assert debt.can_redrive_cancelled
    assert debt.answered_turn == -1


def test_owing_the_caller_arms_the_debt_and_forgets_the_previous_answers_remedies():
    debt = ResponseDebt(
        remedy_attempted=True,
        cancelled_redrives=MAX_CANCELLED_REDRIVES,
        denial_checked=True,
        truncation_remedied=True,
        truncation_redelivered=True,
        truncated_answer="half an answer",
        correction_pending=True,
        continuation_expected=True,
    )

    debt.owe_caller(12.5)

    assert debt.owed_since == 12.5
    assert debt.owed
    assert not debt.remedy_attempted
    assert debt.cancelled_redrives == 0
    assert debt.can_redrive_cancelled
    assert not debt.denial_checked
    assert not debt.truncation_remedied
    assert not debt.truncation_redelivered
    assert debt.truncated_answer == ""
    assert debt.correction_pending
    assert debt.continuation_expected


def test_owing_the_remedy_arms_the_debt_and_expects_a_correction_without_forgetting_the_truncation():
    debt = ResponseDebt(remedy_attempted=True, cancelled_redrives=1, truncated_answer="half", denial_checked=True)

    debt.owe_remedy(3.0)

    assert debt.owed_since == 3.0
    assert debt.correction_pending
    assert not debt.remedy_attempted
    assert debt.cancelled_redrives == 0
    assert debt.truncated_answer == "half"
    assert debt.denial_checked


def test_settling_clears_only_the_debt():
    debt = ResponseDebt(owed_since=5.0, remedy_attempted=True, cancelled_redrives=1, answered_turn=2)

    debt.settle()

    assert not debt.owed
    assert debt.remedy_attempted
    assert debt.cancelled_redrives == 1
    assert debt.answered_turn == 2


def test_reopening_owes_the_caller_again_only_for_the_turn_that_was_answered():
    debt = ResponseDebt(answered_turn=2)

    debt.reopen(1, 5.0)
    assert debt.answered_turn == 2 and not debt.owed

    debt.reopen(2, 5.0)
    assert debt.answered_turn == -1
    assert debt.owed_since == 5.0


def test_the_remedy_is_taken_once_per_arming():
    debt = ResponseDebt()
    debt.owe_caller(1.0)

    assert debt.take_remedy()
    assert not debt.take_remedy()

    debt.owe_caller(2.0)

    assert debt.take_remedy()


def test_cancelled_redrives_are_budgeted_per_arming():
    debt = ResponseDebt()
    debt.owe_caller(1.0)

    taken = [debt.take_cancelled_redrive() for _ in range(MAX_CANCELLED_REDRIVES)]

    assert taken == list(range(1, MAX_CANCELLED_REDRIVES + 1))
    assert not debt.can_redrive_cancelled

    debt.owe_caller(2.0)

    assert debt.can_redrive_cancelled


def test_the_longest_truncated_answer_is_kept():
    debt = ResponseDebt()

    debt.note_truncated("short")
    debt.note_truncated("a much longer fragment")
    debt.note_truncated("tiny")

    assert debt.truncated_answer == "a much longer fragment"


def test_a_reconnect_counts_and_clears_the_empty_streak():
    debt = ResponseDebt(empty_text_streak=2)

    assert debt.note_reconnect() == 1
    assert debt.empty_text_streak == 0
    assert debt.note_reconnect() == 2


def test_a_produced_response_clears_the_reconnect_and_empty_streaks():
    debt = ResponseDebt(empty_text_streak=2, reconnects=3)

    debt.note_produced()

    assert debt.empty_text_streak == 0
    assert debt.reconnects == 0


def test_the_snapshot_names_the_ladder_position():
    debt = ResponseDebt(remedy_attempted=True, answered_turn=4, empty_text_streak=1, reconnects=2)

    assert debt.snapshot() == {"remedy_attempted": True, "answered_turn": 4, "empty_streak": 1, "reconnects": 2}


def test_each_handler_owns_its_own_debt():
    first = make_web_handler()
    second = make_web_handler()
    third = make_call_handler()

    first.debt.owe_caller(1.0)

    assert first.debt is not second.debt
    assert first.debt is not third.debt
    assert not second.debt.owed
    assert not third.debt.owed


ROUTING_DEBT_DEADLINE = CONTROL_TIMEOUT + TIMEOUTS.PROVIDER_QUIET_DEADLINE


def _tick(**overrides) -> TickContext:
    fields = {
        "now": 100.0,
        "quiet_deadline": TIMEOUTS.PROVIDER_QUIET_DEADLINE,
        "dead_air_budget": TIMEOUTS.DEAD_AIR_BUDGET,
        "routing_deadline": ROUTING_DEBT_DEADLINE,
        "last_audio_out": 0.0,
        "last_provider_event": 0.0,
        "last_response_request": 0.0,
        "self_speaking": False,
        "session_live": True,
        "busy": False,
        "routing_pending": False,
        "reply_held": False,
        "speculation_ready": False,
        "kb_recovery_in_flight": False,
        "greeting": False,
        "tool_in_flight": False,
    }
    fields.update(overrides)
    return TickContext(**fields)


def _completion(**overrides) -> CompletionContext:
    fields = {
        "now": 100.0,
        "verdict": TurnVerdictEnum.EMPTY,
        "produced": False,
        "caller_turn": 3,
        "suppressed": False,
        "route_repaired": False,
        "caller_engaged": False,
        "kb_query": None,
        "off_band_this_turn": False,
        "kb_recovery_taken": False,
        "side_acted": False,
        "response_in_flight": False,
        "tool_in_flight": False,
        "kb_recovery_in_flight": False,
        "tool_prefetched": False,
        "speculation_ready": False,
    }
    fields.update(overrides)
    return CompletionContext(**fields)


def _owed(since: float = 90.0) -> ResponseDebt:
    debt = ResponseDebt()
    debt.owe_caller(since)
    return debt


def test_an_unowed_tick_waits():
    assert ResponseDebt().decide_on_tick(_tick()) is TickActionEnum.WAIT


def test_audio_after_the_debt_settles_it():
    debt = _owed()

    assert debt.decide_on_tick(_tick(last_audio_out=95.0)) is TickActionEnum.SETTLE
    assert not debt.owed


def test_our_own_speech_or_a_dead_session_settles_the_debt():
    assert _owed().decide_on_tick(_tick(self_speaking=True)) is TickActionEnum.SETTLE
    assert _owed().decide_on_tick(_tick(session_live=False)) is TickActionEnum.SETTLE


def test_a_busy_session_waits_without_spending_anything():
    debt = _owed()

    assert debt.decide_on_tick(_tick(busy=True)) is TickActionEnum.WAIT
    assert debt.owed
    assert not debt.remedy_attempted


def test_pending_routing_waits_until_its_own_deadline_then_escalates_without_settling():
    debt = _owed(since=100.0 - ROUTING_DEBT_DEADLINE + 0.1)

    assert debt.decide_on_tick(_tick(routing_pending=True)) is TickActionEnum.WAIT

    debt = _owed(since=100.0 - ROUTING_DEBT_DEADLINE)

    assert debt.decide_on_tick(_tick(routing_pending=True)) is TickActionEnum.ESCALATE_ROUTING
    assert debt.owed


def test_a_ready_speculation_bridges_dead_air_after_the_dead_air_budget():
    early = _owed(since=100.0 - TIMEOUTS.DEAD_AIR_BUDGET + 0.1)
    late = _owed(since=100.0 - TIMEOUTS.DEAD_AIR_BUDGET)

    assert early.decide_on_tick(_tick(speculation_ready=True)) is TickActionEnum.WAIT
    assert late.decide_on_tick(_tick(speculation_ready=True)) is TickActionEnum.BRIDGE_DEAD_AIR
    assert late.owed
    assert not late.remedy_attempted


def test_the_quiet_deadline_counts_from_the_last_provider_event_or_request():
    debt = _owed()

    assert debt.decide_on_tick(_tick(last_provider_event=99.0)) is TickActionEnum.WAIT
    assert debt.decide_on_tick(_tick(last_response_request=99.0)) is TickActionEnum.WAIT
    assert debt.decide_on_tick(_tick(kb_recovery_in_flight=True)) is TickActionEnum.WAIT
    assert debt.decide_on_tick(_tick()) is TickActionEnum.REMEDY


def test_a_quiet_greeting_is_rescued_before_any_remedy():
    debt = _owed()

    assert debt.decide_on_tick(_tick(greeting=True)) is TickActionEnum.RESCUE_GREETING
    assert not debt.remedy_attempted


def test_a_quiet_tool_turn_gets_a_filler_and_the_debt_is_settled():
    debt = _owed()

    assert debt.decide_on_tick(_tick(tool_in_flight=True)) is TickActionEnum.FILLER
    assert not debt.owed
    assert not debt.remedy_attempted


def test_the_tick_ladder_is_remedy_then_escalate():
    debt = _owed()

    assert debt.decide_on_tick(_tick()) is TickActionEnum.REMEDY
    assert debt.remedy_attempted
    assert debt.owed
    assert debt.decide_on_tick(_tick()) is TickActionEnum.ESCALATE
    assert not debt.owed


def test_a_suppressed_completion_changes_nothing():
    debt = _owed()

    assert debt.decide_on_completion(_completion(suppressed=True)) is CompletionActionEnum.NONE
    assert debt == _owed()


def test_a_route_repaired_turn_is_re_driven_once():
    debt = _owed()

    assert debt.decide_on_completion(_completion(route_repaired=True)) is CompletionActionEnum.REDRIVE_ROUTE
    assert debt.remedy_attempted
    assert debt.decide_on_completion(_completion(route_repaired=True)) is CompletionActionEnum.NONE
    assert _owed().decide_on_completion(_completion(route_repaired=True, produced=True)) is CompletionActionEnum.NONE


def test_a_truncated_answer_is_continued_even_when_it_produced_audio():
    action = _owed().decide_on_completion(_completion(verdict=TurnVerdictEnum.TRUNCATED, produced=True))

    assert action is CompletionActionEnum.CONTINUE_TRUNCATED


def test_a_produced_completion_needs_nothing():
    assert _owed().decide_on_completion(_completion(produced=True)) is CompletionActionEnum.NONE


def test_a_cancelled_completion_is_re_driven_within_budget_then_falls_through_to_the_remedy():
    debt = _owed()
    cancelled = _completion(verdict=TurnVerdictEnum.CANCELLED)

    taken = [debt.decide_on_completion(cancelled) for _ in range(MAX_CANCELLED_REDRIVES)]

    assert taken == [CompletionActionEnum.REDRIVE_CANCELLED] * MAX_CANCELLED_REDRIVES
    assert not debt.remedy_attempted
    assert debt.decide_on_completion(cancelled) is CompletionActionEnum.REPROMPT
    assert debt.remedy_attempted


def test_a_cancelled_completion_yields_to_an_engaged_caller():
    debt = _owed()

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.CANCELLED, caller_engaged=True))

    assert action is CompletionActionEnum.NONE
    assert debt.cancelled_redrives == 0


def test_a_cancelled_duplicate_of_an_answered_turn_is_never_re_driven():
    debt = _owed()
    debt.answered_turn = 3

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.CANCELLED))

    assert action is CompletionActionEnum.NONE
    assert debt.cancelled_redrives == 0


def test_a_cancelled_continuation_of_an_answered_turn_is_still_re_driven():
    debt = _owed()
    debt.answered_turn = 3
    debt.continuation_expected = True

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.CANCELLED))

    assert action is CompletionActionEnum.REDRIVE_CANCELLED


def test_a_narrated_search_is_recovered_once_per_turn():
    debt = _owed()

    assert debt.decide_on_completion(_completion(kb_query="часы")) is CompletionActionEnum.RECOVER_NARRATED_SEARCH
    assert debt.remedy_attempted
    assert debt.decide_on_completion(_completion(kb_query="часы", kb_recovery_taken=True)) is CompletionActionEnum.NONE
    assert (
        _owed().decide_on_completion(_completion(kb_query="часы", off_band_this_turn=True)) is CompletionActionEnum.NONE
    )


def test_a_narrated_search_on_an_answered_turn_reopens_the_debt_as_a_correction():
    debt = ResponseDebt(answered_turn=3)

    action = debt.decide_on_completion(_completion(kb_query="часы", now=42.0))

    assert action is CompletionActionEnum.RECOVER_NARRATED_SEARCH
    assert debt.answered_turn == -1
    assert debt.owed_since == 42.0
    assert debt.correction_pending
    assert debt.remedy_attempted


def test_an_answered_turn_is_left_alone():
    debt = ResponseDebt(answered_turn=3)

    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.NONE
    assert not debt.remedy_attempted


def test_a_spent_remedy_escalates_only_when_nothing_else_is_in_flight():
    debt = _owed()
    debt.take_remedy()

    for busy in ("side_acted", "response_in_flight", "tool_in_flight", "kb_recovery_in_flight"):
        assert debt.decide_on_completion(_completion(**{busy: True})) is CompletionActionEnum.NONE
        assert debt.owed

    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.ESCALATE
    assert not debt.owed


def test_a_prefetched_tool_result_beats_a_fabricated_verdict():
    debt = _owed()

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.FABRICATED, tool_prefetched=True))

    assert action is CompletionActionEnum.REDRIVE_TOOL_GROUNDED
    assert debt.remedy_attempted


def test_a_fabricated_tool_result_escalates_and_spends_the_remedy():
    debt = _owed()

    assert (
        debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.FABRICATED))
        is CompletionActionEnum.ESCALATE_FABRICATED
    )
    assert debt.remedy_attempted


def test_a_side_action_consumes_the_remedy_without_a_reprompt():
    debt = _owed()

    assert debt.decide_on_completion(_completion(side_acted=True)) is CompletionActionEnum.NONE
    assert debt.remedy_attempted


def test_a_response_still_in_flight_keeps_the_remedy():
    debt = _owed()

    assert debt.decide_on_completion(_completion(response_in_flight=True)) is CompletionActionEnum.NONE
    assert not debt.remedy_attempted


def test_an_empty_turn_is_reprompted_once_then_escalated():
    debt = _owed()

    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.REPROMPT
    assert debt.remedy_attempted
    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.ESCALATE


@pytest.mark.parametrize("remedy_attempted", [False, True], ids=["before-the-reprompt", "before-the-escalation"])
def test_a_dead_turn_with_a_prepared_answer_takes_it_before_any_remedy_and_spends_nothing(remedy_attempted):
    debt = _owed()
    debt.remedy_attempted = remedy_attempted
    before = (debt.owed_since, debt.remedy_attempted, debt.cancelled_redrives)

    action = debt.decide_on_completion(_completion(speculation_ready=True))

    assert action is CompletionActionEnum.DELIVER_SPECULATION
    assert (debt.owed_since, debt.remedy_attempted, debt.cancelled_redrives) == before


def test_a_truncated_answer_is_continued_first_and_redelivered_second():
    debt = _owed()

    assert debt.decide_on_truncation("Мы работаем с") is TruncationActionEnum.CONTINUE
    assert debt.truncation_remedied
    assert debt.continuation_expected

    debt.continuation_expected = False

    assert debt.decide_on_truncation("Мы работаем с девяти") is TruncationActionEnum.REDELIVER
    assert debt.truncated_answer == "Мы работаем с девяти"

    debt.truncation_redelivered = True

    assert debt.decide_on_truncation("Мы") is TruncationActionEnum.NONE


def test_a_truncation_while_a_continuation_is_expected_only_marks_the_remedy():
    debt = ResponseDebt(continuation_expected=True)

    assert debt.decide_on_truncation("Мы работаем") is TruncationActionEnum.NONE
    assert debt.truncation_remedied


def test_the_reconnect_and_empty_text_budgets_read_the_limits():
    debt = ResponseDebt()

    assert debt.can_reconnect
    for _ in range(LIMITS.MAX_CONSECUTIVE_RECONNECTS):
        debt.note_reconnect()
    assert not debt.can_reconnect

    assert not debt.empty_text_exhausted
    debt.empty_text_streak = LIMITS.EMPTY_TEXT_RECONNECT_THRESHOLD
    assert debt.empty_text_exhausted
