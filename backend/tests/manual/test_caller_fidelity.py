from types import SimpleNamespace

import pytest

from src.enums.telephony import SpeakerEnum
from src.infrastructure.transcription import SpeechWord, TranscriptUpdate
from tests.manual import _caller_fidelity as fidelity
from tests.manual._caller_bridge import BridgeRun, _playback_evidence
from tests.manual._caller_fidelity import (
    CallerFindings,
    CallerStimulus,
    SpokenEvidence,
    StimulusFinding,
    _word_overlap,
    delivered_dialogue,
    delivered_latencies,
    delivered_utterances,
    playback_context,
    reconcile_fidelity,
)
from tests.manual._caller_stream import FRAME_BYTES, AudioBuffer


def test_fidelity_context_distinguishes_captions_from_paced_and_amended_speech():
    run = BridgeRun(
        marks={"recording_started": 10.0},
        transcript_events=[
            {"type": "transcript", "speaker": "assistant", "text": "Завтра", "sequence": 1, "at": 11.0},
            {"type": "transcript", "speaker": "assistant", "text": "Завтра в три, верно?", "sequence": 1, "at": 13.0},
        ],
    )
    with pytest.raises(ValueError, match="independent assistant"):
        playback_context(run, [])
    run.assistant_audio_pcm = b"\x01\x01" * (FRAME_BYTES // 2) + bytes(FRAME_BYTES)
    run.audio_frames = [
        {
            "direction": "assistant",
            "at": at,
            "rms": rms,
            "pending_bytes": 0,
            "bytes": FRAME_BYTES,
            "recording_offset_bytes": index * FRAME_BYTES,
        }
        for index, (at, rms) in enumerate([(12.0, 500), (12.5, 0)])
    ]
    rows = [
        {
            "start": 12.0,
            "end": 12.04,
            "text": "Завтра",
            "words": [{"text": "Завтра", "end_ms": 240}],
            "pcm_start": 0,
            "pcm_stop": 2 * FRAME_BYTES,
        }
    ]
    heard = playback_context(run, rows)
    assert heard["assistant_speech"] == [{"start": 2.0, "end": pytest.approx(2.54), "text": "Завтра"}]
    assert "верно" not in str(heard) and "amended_at" not in str(heard)
    assert heard["assistant_audible_intervals"] == [[2.0, 2.04]]
    assert heard["assistant_queue_empty_intervals"] == [[2.0, 2.04], [2.5, 2.54]]
    for words in ([], [{"text": ""}]):
        with pytest.raises(ValueError, match="independent assistant"):
            playback_context(run, [{**rows[0], "words": words}])
    retained_pcm = run.assistant_audio_pcm
    run.assistant_audio_pcm = b"\x01\x01" * FRAME_BYTES
    for missing in (0, 1):
        retained = run.audio_frames.pop(missing)
        with pytest.raises(ValueError, match="Unavailable assistant PCM timing"):
            playback_context(run, rows)
        run.audio_frames.insert(missing, retained)
    run.assistant_audio_pcm = retained_pcm
    with pytest.raises(ValueError, match="Unavailable assistant PCM timing"):
        playback_context(run, [{**rows[0], "pcm_stop": len(run.assistant_audio_pcm) + 2}])
    padding = 200
    run.assistant_audio_pcm = bytes(padding) + retained_pcm + bytes(padding)
    for frame in run.audio_frames:
        frame["recording_offset_bytes"] += padding
    rows[0]["pcm_stop"] = len(run.assistant_audio_pcm)
    assert playback_context(run, rows)["assistant_speech"] == heard["assistant_speech"]
    for offset in (0, len(run.assistant_audio_pcm) - 1):
        padded_pcm = run.assistant_audio_pcm
        run.assistant_audio_pcm = padded_pcm[:offset] + b"\x01" + padded_pcm[offset + 1 :]
        with pytest.raises(ValueError, match="Unavailable assistant PCM timing"):
            playback_context(run, rows)
        run.assistant_audio_pcm = padded_pcm
    run.audio_frames.clear()
    with pytest.raises(ValueError, match="Unavailable assistant PCM timing"):
        playback_context(run, rows)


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
    utterances[1]["words"][1]["overlap_seconds"] = 0.025
    findings.checks[0].evidence.append(SpokenEvidence(utterance=1, first_word=1, stop_word=2))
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


@pytest.mark.parametrize("directed,played", [(False, "unrelated"), (True, "target"), (True, "unrelated")])
async def test_recognized_directed_words_overlap_the_selected_target(monkeypatch, directed, played):
    class Stream:
        async def send(self, pcm):
            assert pcm

        async def finish(self):
            pass

        async def __aiter__(self):
            yield TranscriptUpdate("Стоп", True, (SpeechWord("Стоп", 0, 40),))

    monkeypatch.setattr(fidelity, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: Stream()))
    run = BridgeRun(
        events=[{"type": "directed_interruption", "item_id": "target", "at": 1.0}] if directed else [],
        audio_frames=[
            {"direction": "caller", "at": 1.0, "rms": 500, "recording_offset_bytes": 0, "bytes": 1920},
            {
                "direction": "assistant",
                "at": 1.0,
                "rms": 500,
                "item_id": played,
                "item_spans": [{"item_id": played, "offset_bytes": 0, "bytes": 1920, "rms": 500}],
            },
        ],
        caller_audio_pcm=b"\x01\x01" * 960,
    )
    recognized = await fidelity.recognize_utterances(run, SpeakerEnum.CALLER)
    assert recognized[0]["words"][0]["overlap_seconds"] == pytest.approx(
        0.04 if not directed or played == "target" else 0.0
    )


@pytest.mark.parametrize(
    "target_audible,target_bytes,copies,expected",
    [(False, 960, 1, 0), (True, 960, 1, 0.02), (True, 960, 2, 0.02), (True, 1920, 1, 0.04)],
)
async def test_mixed_playback_cannot_lend_another_items_words_to_target(
    monkeypatch,
    target_audible,
    target_bytes,
    copies,
    expected,
):
    class Stream:
        async def send(self, pcm):
            assert pcm

        async def finish(self):
            pass

        async def __aiter__(self):
            yield TranscriptUpdate("Стоп", True, (SpeechWord("Стоп", 0, 40),))

    monkeypatch.setattr(fidelity, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: Stream()))
    player = AudioBuffer(1)
    player.append(b"\xe8\x03" * (target_bytes // 2) if target_audible else bytes(target_bytes), "target")
    player.append(b"\xe8\x03" * (FRAME_BYTES // 2), "later")
    pcm = player.frame(1)
    run = BridgeRun(
        events=[{"type": "directed_interruption", "item_id": "target", "at": 1}],
        audio_frames=[
            {"direction": "caller", "at": 1, "rms": 500, "recording_offset_bytes": 0, "bytes": FRAME_BYTES},
            {"direction": "assistant", "at": 1, "rms": 500, **_playback_evidence(pcm, player.frame_spans, {})},
        ],
        caller_audio_pcm=b"\x01\x01" * (FRAME_BYTES // 2),
    )
    if copies == 2:
        run.audio_frames.append(dict(run.audio_frames[-1]))
    recognized = await fidelity.recognize_utterances(run, SpeakerEnum.CALLER)
    assert recognized[0]["words"][0]["overlap_seconds"] == pytest.approx(expected)
    findings = CallerFindings(
        checks=[
            StimulusFinding(
                name="stop",
                met=True,
                opportunity_available=True,
                evidence=[SpokenEvidence(utterance=0, first_word=0, stop_word=1)],
                reason="Стоп",
            )
        ]
    )
    assert reconcile_fidelity((CallerStimulus("stop", "Стоп во время выбранной реплики", True),), findings, recognized)[
        "stop"
    ]["met"] is (expected >= 0.04)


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
    assert [[frame["at"] for frame in group] for group in delivered_utterances(run, SpeakerEnum.CALLER)] == [
        [1, 1.5],
        [3],
    ]


def test_fidelity_context_and_timings_use_forwarded_words_and_paced_audio():
    run = BridgeRun(
        transcript_events=[
            {"type": "transcript", "at": 1, "speaker": "assistant", "text": "Сколько лицензий?", "sequence": 1},
            {"type": "transcript", "at": 3, "speaker": "caller", "text": "Двенадцать"},
        ],
        audio_frames=[
            {"direction": "assistant", "at": 1, "rms": 500},
            {"direction": "assistant", "at": 4, "rms": 500},
        ],
    )
    utterances = [{"start": 2, "end": 3, "text": "Девять"}]
    assert (
        delivered_dialogue(utterances, [{"start": 1, "text": "Сколько лицензий?"}])
        == "assistant: Сколько лицензий?\ncaller: Девять"
    )
    measured = delivered_latencies(run, utterances)[0]
    assert measured["caller_after_assistant_audio_seconds"] == pytest.approx(0.96)
    assert measured["assistant_next_audio_seconds"] == 1
    run.audio_frames.append({"direction": "assistant", "at": 2.5, "rms": 500})
    measured = delivered_latencies(run, utterances)[0]
    assert measured["overlaps_assistant_audio"]
    assert measured["caller_after_assistant_audio_seconds"] is None
    assert measured["assistant_next_audio_seconds"] is None


@pytest.mark.parametrize("audible", [False, True])
async def test_assistant_recognition_uses_only_paced_audio_not_captions(monkeypatch, audible):
    pcm = b"\x01\x10" * 960
    sent = bytearray()

    class Stream:
        async def send(self, value):
            sent.extend(value)

        async def finish(self):
            pass

        async def __aiter__(self):
            yield TranscriptUpdate("Цена", True, (SpeechWord("Цена", 0, 40),))

    monkeypatch.setattr(fidelity, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: Stream()))
    run = BridgeRun(
        assistant_audio_pcm=pcm if audible else bytes(len(pcm)),
        caller_audio_pcm=b"\x02\x20" * 960,
        transcript_events=[
            {"type": "transcript", "speaker": "assistant", "text": "Цена 1200 рублей", "at": 1, "sequence": 1}
        ],
        audio_frames=[
            {
                "direction": "assistant",
                "at": 1,
                "rms": 500 if audible else 0,
                "recording_offset_bytes": 0,
                "bytes": len(pcm),
            }
        ],
    )
    heard = await fidelity.recognize_utterances(run, SpeakerEnum.ASSISTANT)
    assert bytes(sent) == (pcm if audible else b"")
    assert delivered_dialogue([], heard) == ("assistant: Цена" if audible else "")
