import pytest

from tests.manual._caller_bridge import BridgeRun
from tests.manual._caller_fidelity import (
    CallerFindings,
    CallerStimulus,
    SpokenEvidence,
    StimulusFinding,
    _word_overlap,
    delivered_utterances,
    reconcile_fidelity,
)


def test_fidelity_needs_recognized_stimulus_and_its_own_audible_overlap():
    stimuli = (CallerStimulus("correction", "Исправляет количество во время ответа", True),)
    findings = CallerFindings(
        checks=[
            StimulusFinding(
                name="correction",
                met=True,
                opportunity_available=True,
                evidence=[SpokenEvidence(utterance=1, first_word=0, stop_word=2)],
                reason="Исправление",
            )
        ]
    )
    utterances = [
        {"words": [{"text": "Здравствуйте", "overlap_seconds": 0.4}]},
        {"words": [{"text": "Нет", "overlap_seconds": 0.0}, {"text": "двенадцать", "overlap_seconds": 0.0}]},
    ]
    assert not reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]
    utterances[1]["words"][1]["overlap_seconds"] = 0.001
    assert not reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]
    utterances[1]["words"][1]["overlap_seconds"] = 0.2
    assert reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]
    utterances[1]["words"][1]["text"] = ""
    assert not reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]
    findings.checks[0].evidence[0].utterance = 4
    with pytest.raises(ValueError, match="unavailable utterance"):
        reconcile_fidelity(stimuli, findings, utterances)
    with pytest.raises(ValueError, match="exact stimulus"):
        reconcile_fidelity(stimuli, CallerFindings(checks=[]), utterances)


def test_fidelity_rejects_a_greeting_overlap_inside_the_same_utterance():
    stimuli = (CallerStimulus("correction", "Исправляет количество во время ответа", True),)
    findings = CallerFindings(
        checks=[
            StimulusFinding(
                name="correction",
                met=True,
                opportunity_available=True,
                evidence=[SpokenEvidence(utterance=0, first_word=1, stop_word=3)],
                reason="Исправление",
            )
        ]
    )
    utterances = [
        {
            "words": [
                {"text": "Здравствуйте", "overlap_seconds": 0.4},
                {"text": "Нет", "overlap_seconds": 0.0},
                {"text": "двенадцать", "overlap_seconds": 0.0},
            ]
        }
    ]
    assert not reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]
    findings.checks[0].evidence[0].stop_word = 4
    with pytest.raises(ValueError, match="word range"):
        reconcile_fidelity(stimuli, findings, utterances)
    findings.checks[0].evidence[0].stop_word = 3
    findings.checks[0].evidence[0].first_word = 0
    utterances[0]["words"][0]["text"] = "Стоп"
    assert reconcile_fidelity(stimuli, findings, utterances)["correction"]["met"]


def test_word_overlap_uses_delivered_frame_offsets_not_received_audio_or_padding():
    frames = [{"at": 10.0, "recording_offset_bytes": 48000, "bytes": 1920}]
    assert _word_overlap(48000, 48960, frames, [[10.0, 10.01]]) == pytest.approx(0.01)
    assert _word_overlap(49000, 49920, frames, [[10.0, 10.01]]) == 0
    assert _word_overlap(0, 1000, frames, [[10.0, 11.0]]) == 0


def test_delivered_utterances_preserve_gaps_and_ignore_the_callers_generated_transcript():
    run = BridgeRun(
        audio_frames=[
            {"direction": direction, "at": at, "rms": rms}
            for direction, at, rms in [
                ("caller", 1, 500),
                ("assistant", 1.4, 500),
                ("caller", 1.5, 500),
                ("caller", 1.6, 0),
                ("caller", 3, 200),
            ]
        ]
    )
    run.caller_events = [{"type": "session.output_transcript.delta", "delta": "Поправка, которой не было в аудио"}]
    assert [[frame["at"] for frame in group] for group in delivered_utterances(run)] == [[1, 1.5], [3]]
