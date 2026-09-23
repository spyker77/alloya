import json

import pytest
from tests.manual import check_call_kpis as kpis

from src.handlers.call_helpers.state import HeardSourceEnum, TurnLatencyTracker

OLD_SHAPE = {
    "type": "call_ended",
    "compensations": {"dead_turn_reprompt": 1, "response_owed_reconnect": 1},
    "turn_latency": {
        "turn_count": 2,
        "inference": {"values_ms": [511.8, 2252.2]},
        "felt": {"values_ms": [611.8, 7352.2]},
    },
    "caller_turns": {"model": 2},
}
NEW_SHAPE = {
    "compensations": {"kb_off_band_answer": 1, "transcript_ambiguous": 2},
    "turn_latency": {
        "turn_count": 3,
        "unanswered": 1,
        "inference": {"values_ms": [900.0, 2400.0]},
        "felt": {"values_ms": [1000.0, 2500.0]},
        "first_audio": {"values_ms": [1000.0, 1300.0, 400.0]},
        "sources": {
            "first_audio": {"provider": 1, "filler": 1, "repeat_request": 1},
            "answer": {"provider": 1, "off_band_answer": 1},
        },
    },
    "caller_turns": {"model": 2, "cap": 1},
}


def test_records_are_found_at_any_depth_and_scored():
    payload = {"runs": [{"result": {"events": [{"type": "audio"}, OLD_SHAPE]}}], "row": NEW_SHAPE}
    calls = [kpis.score_call(record, "bank.json") for record in kpis.call_records(payload)]
    assert [call["answered"] for call in calls] == [2, 2]
    assert [call["unanswered"] for call in calls] == [0, 1]
    assert calls[0]["ladder_events"] == 2
    assert calls[1]["answer_sources"] == {"provider": 1, "off_band_answer": 1}


def test_summary_reports_percentiles_sources_and_call_shares():
    calls = [kpis.score_call(OLD_SHAPE, "a.json"), kpis.score_call(NEW_SHAPE, "b.json")]
    summary = kpis.summarize(calls)
    assert summary["calls"] == 2
    assert summary["calls_with_source_attribution"] == 1
    assert summary["answered_turns"] == 4
    assert summary["unanswered_turns"] == 1
    assert summary["felt_ms"] == {"p50": 1000.0, "p90": 7352.2, "max": 7352.2}
    assert summary["first_audio_ms"] == {"p50": 1000.0, "p90": 1300.0}
    assert summary["first_audio_sources"] == {"provider": 1, "filler": 1, "repeat_request": 1}
    assert summary["calls_with_ladder_events"] == 1
    assert summary["compensation_call_shares"] == {
        "dead_turn_reprompt": 0.5,
        "kb_off_band_answer": 0.5,
        "response_owed_reconnect": 0.5,
        "transcript_ambiguous": 0.5,
    }
    assert summary["compensation_totals"]["transcript_ambiguous"] == 2


def test_empty_bank_summary_has_no_percentiles():
    summary = kpis.summarize([])
    assert summary["calls"] == 0
    assert summary["felt_ms"] == {"p50": None, "p90": None, "max": None}
    assert summary["compensation_call_shares"] == {}


def test_summary_preserves_silent_turns_from_the_runtime_tracker():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)
    tracker.mark_speech_stopped(5.0)
    tracker.mark_first_audio(5.8, HeardSourceEnum.PROVIDER)
    record = {"compensations": {}, "turn_latency": tracker.to_summary()}

    call = kpis.score_call(record, "runtime")
    summary = kpis.summarize([call])

    assert call["turn_count"] == 2
    assert summary["answered_turns"] == 1
    assert summary["unanswered_turns"] == 1
    assert summary["first_audio_ms"] == {"p50": 800.0, "p90": 800.0}


@pytest.mark.parametrize(("share", "expected"), [(0.5, 20), (0.9, 40), (1.0, 40)])
def test_percentile_uses_nearest_rank(share, expected):
    assert kpis.percentile([40, 10, 30, 20], share) == expected


def test_harness_files_that_are_not_json_are_skipped(tmp_path):
    (tmp_path / "bank.json").write_text(json.dumps({"events": [OLD_SHAPE]}))
    (tmp_path / "broken.json").write_text("{not json")
    calls = kpis.load_harness_calls(sorted(tmp_path.glob("*.json")))
    assert [call["origin"] for call in calls] == ["bank.json"]


TAPED_SHAPE = {
    "compensations": {"transcript_ambiguous": 1},
    "turn_latency": {"turn_count": 2, "inference": {"values_ms": [700.0]}, "felt": {"values_ms": [800.0]}},
    "turn_tape": [
        {"kind": "speech", "at_ms": 100, "caller_turn": 0},
        {"kind": "commit", "at_ms": 900, "caller_turn": 1, "reason": "model", "provisional": False},
        {
            "kind": "transcript",
            "at_ms": 1200,
            "caller_turn": 1,
            "source": ["item_1", 0],
            "raw": "Сначала помогите",
            "delta": "Сначала помогите",
            "ambiguous": False,
            "cumulative_seen": False,
            "consumed_chars": 0,
        },
        {"kind": "commit", "at_ms": 2000, "caller_turn": 1, "reason": "cap", "provisional": False},
        {
            "kind": "transcript",
            "at_ms": 2300,
            "caller_turn": 1,
            "source": ["item_2", 0],
            "raw": "Сначала помогите с ошибкой",
            "delta": " с ошибкой",
            "ambiguous": False,
            "cumulative_seen": True,
            "consumed_chars": 16,
        },
        {"kind": "speech", "at_ms": 4000, "caller_turn": 1},
        {"kind": "commit", "at_ms": 5000, "caller_turn": 2, "reason": "model", "provisional": False},
        {
            "kind": "transcript",
            "at_ms": 5300,
            "caller_turn": 2,
            "source": ["item_3", 0],
            "raw": "Вернёмся к покупке",
            "delta": "Вернёмся к покупке",
            "ambiguous": True,
            "cumulative_seen": True,
            "consumed_chars": 26,
        },
        {"kind": "reject", "at_ms": 5301, "caller_turn": 2, "raw": "Вернёмся к покупке"},
    ],
}


def test_ambiguous_transcripts_are_captured_with_their_context():
    call = kpis.score_call(TAPED_SHAPE, "bank.json")

    (capture,) = call["ambiguity"]
    assert [entry["kind"] for entry in capture] == ["commit", "transcript", "speech", "commit", "transcript"]
    assert capture[-1]["ambiguous"] is True
    assert capture[-1]["raw"] == "Вернёмся к покупке"


def test_the_summary_counts_ambiguity_per_call():
    calls = [
        kpis.score_call(TAPED_SHAPE, "a.json"),
        kpis.score_call({"compensations": {}, "turn_latency": {}}, "b.json"),
    ]

    summary = kpis.summarize(calls)

    assert summary["ambiguous_transcripts"] == 1
    assert summary["calls_with_ambiguity"] == 1
    assert calls[1]["ambiguity"] == []


def test_a_tape_without_ambiguity_yields_no_captures():
    tape = [entry for entry in TAPED_SHAPE["turn_tape"] if not entry.get("ambiguous")]

    assert kpis.ambiguity_captures(tape, kpis.AMBIGUITY_CONTEXT) == []


BUDGET_SHAPE = {
    "compensations": {},
    "turn_latency": {
        "turn_count": 2,
        "unanswered": 0,
        "inference": {"values_ms": [700.0, 900.0]},
        "felt": {"values_ms": [1000.0, 1200.0]},
        "turns": [
            {
                "speech_stopped_at_ms": 10000,
                "first_audio_at_ms": 11400,
                "first_audio_source": "provider",
                "answer_at_ms": 11400,
                "answer_source": "provider",
            },
            {
                "speech_stopped_at_ms": 20000,
                "first_audio_at_ms": 20900,
                "first_audio_source": "filler",
                "answer_at_ms": 22100,
                "answer_source": "off_band_answer",
            },
        ],
    },
    "turn_tape": [
        {
            "kind": "eou",
            "at_ms": 10250,
            "caller_turn": 1,
            "rung": 0,
            "threshold": 0.99,
            "probability": 0.995,
            "complete": True,
            "scoring_ms": 40,
        },
        {
            "kind": "commit",
            "at_ms": 10300,
            "caller_turn": 1,
            "reason": "model",
            "provisional": False,
            "vad_closed_at_ms": 10000,
        },
        {"kind": "request", "at_ms": 10550, "caller_turn": 1},
        {"kind": "response", "at_ms": 10800, "caller_turn": 1, "response_id": "resp_1"},
        {
            "kind": "eou",
            "at_ms": 20200,
            "caller_turn": 2,
            "rung": 0,
            "threshold": 0.99,
            "probability": 0.5,
            "complete": False,
            "scoring_ms": 38,
        },
        {
            "kind": "eou",
            "at_ms": 20500,
            "caller_turn": 2,
            "rung": 1,
            "threshold": 0.96,
            "probability": 0.97,
            "complete": True,
            "scoring_ms": 42,
        },
        {
            "kind": "commit",
            "at_ms": 20520,
            "caller_turn": 2,
            "reason": "rescore",
            "provisional": True,
            "vad_closed_at_ms": 20000,
        },
        {"kind": "confirm", "at_ms": 20700, "caller_turn": 2, "reason": "rescore"},
        {"kind": "request", "at_ms": 20950, "caller_turn": 2},
    ],
}


def test_the_turn_budget_reads_every_slice_from_the_tape_and_the_heard_stamps():
    rows = kpis.turn_budget(BUDGET_SHAPE["turn_tape"], BUDGET_SHAPE["turn_latency"]["turns"])

    assert rows == [
        {
            "turn": 1,
            "reason": "model",
            "silence_wait_ms": 300,
            "spacing_ms": 250,
            "provider_lead_ms": 250,
            "provider_audio_ms": 600,
            "answer_tail_ms": 0,
            "felt_ms": 1400,
            "search_ms": None,
            "generation_ms": None,
            "verdict_ms": None,
            "synthesis_ms": None,
            "rescue_wait_ms": None,
            "rescue_lead_ms": None,
            "announce_ms": None,
            "swap_ms": None,
            "destination_ms": None,
            "eou_scoring_ms": [40],
            "eou_probabilities": [0.995],
        },
        {
            "turn": 2,
            "reason": "rescore",
            "silence_wait_ms": 700,
            "spacing_ms": 250,
            "provider_lead_ms": None,
            "provider_audio_ms": None,
            "answer_tail_ms": 1200,
            "felt_ms": 2100,
            "search_ms": None,
            "generation_ms": None,
            "verdict_ms": None,
            "synthesis_ms": None,
            "rescue_wait_ms": None,
            "rescue_lead_ms": None,
            "announce_ms": None,
            "swap_ms": None,
            "destination_ms": None,
            "eou_scoring_ms": [38, 42],
            "eou_probabilities": [0.5, 0.97],
        },
    ]


def test_the_budget_groups_by_time_not_by_the_planes_turn_counter():
    tape = [
        {
            "kind": "commit",
            "at_ms": 1000,
            "caller_turn": 3,
            "reason": "model",
            "provisional": False,
            "vad_closed_at_ms": 900,
        },
        {"kind": "request", "at_ms": 1250, "caller_turn": 2},
        {"kind": "response", "at_ms": 1370, "caller_turn": 3},
    ]
    turns = [
        {
            "speech_stopped_at_ms": 900,
            "first_audio_at_ms": 1770,
            "first_audio_source": "provider",
            "answer_at_ms": 1770,
            "answer_source": "provider",
        }
    ]

    (row,) = kpis.turn_budget(tape, turns)

    assert (
        row["silence_wait_ms"],
        row["spacing_ms"],
        row["provider_lead_ms"],
        row["provider_audio_ms"],
        row["felt_ms"],
    ) == (100, 250, 120, 400, 870)


def test_the_summary_reports_budget_percentiles_over_the_slices_that_exist():
    summary = kpis.summarize([kpis.score_call(BUDGET_SHAPE, "a.json")])

    assert summary["budget"]["silence_wait_ms"] == {"p50": 700, "p90": 700, "turns": 2}
    assert summary["budget"]["provider_lead_ms"] == {"p50": 250, "p90": 250, "turns": 1}
    assert summary["budget"]["felt_ms"]["turns"] == 2
    assert summary["eou_scoring_ms"] == {"p50": 40, "p90": 42}


def test_the_summary_reports_the_answer_verdict_counts():
    call = kpis.score_call(
        {"compensations": {"kb_unconfirmed_action": 2, "kb_answer_cut": 1}, "turn_latency": {}},
        "verdicts.json",
    )

    summary = kpis.summarize([call])

    assert summary["answer_verdicts"] == {"rejected": 2, "cut": 1}


def test_a_call_without_a_tape_has_an_empty_budget():
    summary = kpis.summarize([kpis.score_call({"compensations": {}, "turn_latency": {}}, "old.json")])

    assert all(stats["turns"] == 0 for stats in summary["budget"].values())
    assert summary["eou_scoring_ms"] == {}


def test_commits_recorded_before_the_stamps_yield_no_budget_rows():
    tape = [{"kind": "commit", "at_ms": 900, "caller_turn": 1, "reason": "model", "provisional": False}]

    assert kpis.turn_budget(tape, []) == []


def _stage(at_ms: int, stage: str, caller_turn: int = 1) -> dict:
    return {"kind": "stage", "at_ms": at_ms, "caller_turn": caller_turn, "stage": stage}


def test_the_budget_splits_the_answer_tail_into_rescue_and_handoff_slices():
    tape = [
        {
            "kind": "commit",
            "at_ms": 1050,
            "caller_turn": 1,
            "reason": "model",
            "provisional": False,
            "vad_closed_at_ms": 1000,
        },
        {"kind": "request", "at_ms": 1200, "caller_turn": 1},
        _stage(1300, "search_started"),
        _stage(1700, "search_done"),
        _stage(3200, "generation_done"),
        _stage(3600, "synthesis_done"),
        _stage(3650, "verdict_done"),
        _stage(4100, "rescue_playback"),
        {
            "kind": "commit",
            "at_ms": 9050,
            "caller_turn": 2,
            "reason": "model",
            "provisional": False,
            "vad_closed_at_ms": 9000,
        },
        _stage(9600, "announcement_started", 2),
        _stage(11600, "announcement_done", 2),
        _stage(12100, "swap_done", 3),
        _stage(12150, "destination_requested", 3),
    ]
    turns = [
        {
            "speech_stopped_at_ms": 1000,
            "first_audio_at_ms": 2000,
            "first_audio_source": "filler",
            "answer_at_ms": 4100,
            "answer_source": "off_band_answer",
        },
        {
            "speech_stopped_at_ms": 9000,
            "first_audio_at_ms": 9600,
            "first_audio_source": "route_announcement",
            "answer_at_ms": 13400,
            "answer_source": "provider",
        },
    ]

    rows = kpis.turn_budget(tape, turns)

    rescue = {
        name: rows[0][name]
        for name in ("search_ms", "generation_ms", "verdict_ms", "synthesis_ms", "rescue_wait_ms", "rescue_lead_ms")
    }
    assert rescue == {
        "search_ms": 400,
        "generation_ms": 1500,
        "verdict_ms": 450,
        "synthesis_ms": 400,
        "rescue_wait_ms": 450,
        "rescue_lead_ms": 3100,
    }
    assert {name: rows[0][name] for name in ("announce_ms", "swap_ms", "destination_ms")} == {
        "announce_ms": None,
        "swap_ms": None,
        "destination_ms": None,
    }
    handoff = {name: rows[1][name] for name in ("announce_ms", "swap_ms", "destination_ms", "felt_ms")}
    assert handoff == {"announce_ms": 2000, "swap_ms": 500, "destination_ms": 1300, "felt_ms": 4400}
    assert rows[1]["search_ms"] is None


def test_production_records_decompose_from_heard_stamps_and_stages_without_the_tape():
    record = {
        "compensations": {},
        "turn_latency": {
            "turn_count": 1,
            "unanswered": 0,
            "felt": {"values_ms": [3100.0]},
            "first_audio": {"values_ms": [1000.0]},
            "turns": [
                {
                    "speech_stopped_at_ms": 1000,
                    "first_audio_at_ms": 2000,
                    "first_audio_source": "filler",
                    "answer_at_ms": 4100,
                    "answer_source": "off_band_answer",
                }
            ],
        },
        "stages": [
            _stage(1300, "search_started"),
            _stage(1700, "search_done"),
            _stage(3200, "generation_done"),
            _stage(4100, "rescue_playback"),
        ],
    }

    budget = kpis.score_call(record, "prod")["budget"]

    assert [(row["search_ms"], row["generation_ms"], row["rescue_lead_ms"], row["felt_ms"]) for row in budget] == [
        (400, 1500, 3100, 3100)
    ]


def test_an_announcement_abandoned_before_it_played_does_not_own_the_handoff_slices():
    tape = [
        {
            "kind": "commit",
            "at_ms": 1050,
            "caller_turn": 1,
            "reason": "model",
            "provisional": False,
            "vad_closed_at_ms": 1000,
        },
        {"kind": "request", "at_ms": 1200, "caller_turn": 1},
        _stage(1300, "search_started"),
        _stage(1600, "search_done"),
        _stage(1400, "announcement_started"),
        _stage(1780, "announcement_done"),
        _stage(2500, "announcement_started"),
        _stage(7500, "announcement_done"),
        _stage(7520, "swap_done"),
        _stage(7650, "destination_requested"),
    ]
    turns = [
        {
            "speech_stopped_at_ms": 1000,
            "first_audio_at_ms": 2900,
            "first_audio_source": "route_announcement",
            "answer_at_ms": 7700,
            "answer_source": "off_band_answer",
        }
    ]

    (row,) = kpis.turn_budget(tape, turns)

    assert row["announce_ms"] == 5000
    assert row["swap_ms"] == 20
    assert row["destination_ms"] == 180
    assert row["search_ms"] == 300
