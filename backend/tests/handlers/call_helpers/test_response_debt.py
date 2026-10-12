from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.response_debt import (
    MAX_CANCELLED_REDRIVES,
    CompletionActionEnum,
    CompletionContext,
    ResponseDebt,
    TickActionEnum,
    TickContext,
)
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum, TurnVerdictEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS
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
        continuation_expected=True,
    )

    debt.owe_caller(12.5)

    assert debt.owed_since == 12.5
    assert debt.owed
    assert not debt.remedy_attempted
    assert debt.cancelled_redrives == 0
    assert debt.can_redrive_cancelled
    assert debt.continuation_expected


def test_settling_clears_only_the_debt():
    debt = ResponseDebt(owed_since=5.0, remedy_attempted=True, cancelled_redrives=1)
    debt.mark_answered(2, None)

    debt.settle()

    assert not debt.owed
    assert debt.remedy_attempted
    assert debt.cancelled_redrives == 1
    assert debt.answered_turn == 2


def test_reopening_owes_the_caller_again_only_for_the_turn_that_was_answered():
    debt = ResponseDebt()
    response = ResponseOrigin(0, 2, NO_TOOLS, ResponsePurposeEnum.ANSWER)
    debt.mark_answered(2, response)
    response.caller_turn = 3

    debt.reopen(1, 5.0)
    assert debt.answered_turn == 2 and not debt.owed
    assert debt.answered_by is response

    debt.reopen(2, 5.0)
    assert debt.answered_turn == -1
    assert debt.answered_by is None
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


def test_a_reconnect_counts_against_its_budget():
    debt = ResponseDebt()

    assert debt.note_reconnect() == 1
    assert debt.note_reconnect() == 2


def test_a_produced_response_earns_back_the_reconnect_budget():
    debt = ResponseDebt(reconnects=3)

    debt.note_produced()

    assert debt.reconnects == 0


def test_the_snapshot_names_the_ladder_position():
    debt = ResponseDebt(remedy_attempted=True, reconnects=2)
    debt.mark_answered(4, None)

    assert debt.snapshot() == {"remedy_attempted": True, "answered_turn": 4, "reconnects": 2}


def test_each_handler_owns_its_own_debt():
    first = make_web_handler()
    second = make_web_handler()
    third = make_call_handler()

    first.debt.owe_caller(1.0)

    assert first.debt is not second.debt
    assert first.debt is not third.debt
    assert not second.debt.owed
    assert not third.debt.owed


def _tick(**overrides) -> TickContext:
    fields = {
        "now": 100.0,
        "quiet_deadline": TIMEOUTS.PROVIDER_QUIET_DEADLINE,
        "last_audio_out": 0.0,
        "last_provider_event": 0.0,
        "last_response_request": 0.0,
        "self_speaking": False,
        "session_live": True,
        "busy": False,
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
        "side_acted": False,
        "response_in_flight": False,
        "tool_in_flight": False,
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


def test_the_quiet_deadline_counts_from_the_last_provider_event_or_request():
    debt = _owed()

    assert debt.decide_on_tick(_tick(last_provider_event=99.0)) is TickActionEnum.WAIT
    assert debt.decide_on_tick(_tick(last_response_request=99.0)) is TickActionEnum.WAIT
    assert debt.decide_on_tick(_tick()) is TickActionEnum.REMEDY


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


def test_native_deadline_exhaustion_terminates_without_spending_a_new_recovery_attempt():
    debt = _owed()
    debt.mark_answered(2, None)

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.DEADLINE_EXHAUSTED))

    assert action is CompletionActionEnum.TERMINATE
    assert not debt.owed and not debt.remedy_attempted
    assert debt.cancelled_redrives == debt.reconnects == 0
    assert debt.answered_turn == 2
    assert debt.decide_on_tick(_tick()) is TickActionEnum.WAIT


def test_native_deadline_exhaustion_does_not_replace_an_answer_or_an_engaged_caller():
    for fields in ({"suppressed": True}, {"caller_engaged": True}):
        debt = _owed()
        assert (
            debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.DEADLINE_EXHAUSTED, **fields))
            is CompletionActionEnum.NONE
        )
        assert debt == _owed()
    debt = ResponseDebt()
    debt.mark_answered(3, None)
    exhausted = _completion(verdict=TurnVerdictEnum.DEADLINE_EXHAUSTED)
    assert debt.decide_on_completion(exhausted) is CompletionActionEnum.NONE
    debt.continuation_expected = True
    assert debt.decide_on_completion(exhausted) is CompletionActionEnum.TERMINATE
    assert debt.answered_turn == 3


def test_a_cancelled_duplicate_of_an_answered_turn_is_never_re_driven():
    debt = _owed()
    debt.mark_answered(3, None)

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.CANCELLED))

    assert action is CompletionActionEnum.NONE
    assert debt.cancelled_redrives == 0


def test_a_cancelled_continuation_of_an_answered_turn_is_still_re_driven():
    debt = _owed()
    debt.mark_answered(3, None)
    debt.continuation_expected = True

    action = debt.decide_on_completion(_completion(verdict=TurnVerdictEnum.CANCELLED))

    assert action is CompletionActionEnum.REDRIVE_CANCELLED


def test_an_answered_turn_is_left_alone():
    debt = ResponseDebt()
    debt.mark_answered(3, None)

    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.NONE
    assert not debt.remedy_attempted


def test_a_spent_remedy_escalates_only_when_nothing_else_is_in_flight():
    debt = _owed()
    debt.take_remedy()

    for busy in ("side_acted", "response_in_flight", "tool_in_flight"):
        assert debt.decide_on_completion(_completion(**{busy: True})) is CompletionActionEnum.NONE
        assert debt.owed

    assert debt.decide_on_completion(_completion()) is CompletionActionEnum.ESCALATE
    assert not debt.owed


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


def test_the_reconnect_budget_reads_the_limit():
    debt = ResponseDebt()

    assert debt.can_reconnect
    for _ in range(LIMITS.MAX_CONSECUTIVE_RECONNECTS):
        debt.note_reconnect()
    assert not debt.can_reconnect
