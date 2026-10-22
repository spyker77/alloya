import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.enums.telephony import SpeakerEnum
from tests.manual import probe_realtime_caller as probe
from tests.manual._caller_bridge import BridgeRun
from tests.manual._caller_stream import FRAME_BYTES, PCM_RATE, CallerCoach, CallerModel
from tests.manual._conversation_spec import SCENARIOS, ConvResult


def test_barge_score_rejects_unrelated_later_audio_and_absent_stimuli():
    marks = {"a0.barge_start": 1.0}
    assert probe._score_beat("barge_in_overlap_ms", [(3.0, "audio")], marks) == -1
    assert probe._score_beat("barge_in_overlap_ms", [], marks) == -1
    assert probe._score_beat("barge_in_overlap_ms", [(1.0, "audio")], {}) is None
    assert probe._score_beat("barge_in_overlap_ms", [(1.0, "audio"), (1.02, "user_on")], marks) == 20


@pytest.mark.parametrize("reason", ["assistant_request", "client_end", None, "silence_timeout"])
def test_realtime_behavior_grades_the_terminal_not_a_synthetic_tool(reason):
    ending = next(case for case in SCENARIOS if case.name == "ends_call_on_goodbye")
    ordinary = next(case for case in SCENARIOS if case.name == "price_quote")
    result = ConvResult(
        "",
        "Тверская, 12. До свидания!",
        [],
        audio_bytes=100,
        end_reason=reason,
        server_turns=[("user", "Какой адрес?"), ("assistant", "Тверская, 12."), ("user", "До свидания!")],
    )
    assert probe._deterministic_ok(result, ending.expect) is (reason == "assistant_request")
    assert probe._deterministic_ok(result, ordinary.expect) is (reason in ("assistant_request", "client_end"))
    result.error = "bridge failed"
    assert not probe._deterministic_ok(result, ending.expect)


@pytest.mark.parametrize("model", [CallerModel.ELEVEN_MINI, CallerModel.ELEVEN_MAX])
@pytest.mark.parametrize("directed", [False, True])
@pytest.mark.parametrize(
    "qualified,ending", [(False, "assistant_request"), (True, "silence_timeout"), (True, "assistant_request")]
)
async def test_fidelity_scores_delivered_stimuli_and_complete_ending(
    monkeypatch,
    tmp_path,
    model,
    qualified,
    ending,
    directed,
):
    output = tmp_path / "bank"
    cfg = probe.RunConfig(
        ["lookup-correction"],
        "medium",
        1,
        False,
        False,
        None,
        model,
        CallerCoach.OFF,
        output,
        False,
        directed,
    )
    run = BridgeRun(
        conv=ConvResult("", "", [], end_reason=ending),
        assistant_audio_pcm=b"\x01\x01" * PCM_RATE,
        audio_frames=[
            {
                "direction": "assistant",
                "at": 3 + index * 0.04,
                "rms": 500,
                "bytes": FRAME_BYTES,
                "recording_offset_bytes": index * FRAME_BYTES,
            }
            for index in range(25)
        ],
    )
    bridge = AsyncMock(return_value=run)
    judge = AsyncMock(return_value=SimpleNamespace(model_dump=lambda: {"passed": True}))
    monkeypatch.setattr(probe, "frozen_sources", lambda: {})
    monkeypatch.setattr(probe, "sources_unchanged", lambda _: True)
    monkeypatch.setattr(probe, "_setup_assistant", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(probe, "bridge_run", bridge)
    monkeypatch.setattr(probe, "save_bridge_run", Mock())

    async def recognize(run, speaker):
        return [
            {
                "start": 1 if speaker == SpeakerEnum.CALLER else 3,
                "end": 4,
                "text": "Мужская",
                "words": [{"text": "Мужская"}],
                "pcm_start": 0,
                "pcm_stop": len(run.assistant_audio_pcm),
            }
        ]

    recognition = AsyncMock(side_effect=recognize)
    monkeypatch.setattr(probe, "recognize_utterances", recognition)
    monkeypatch.setattr(probe, "assess_caller", AsyncMock(return_value={"correction": {"met": qualified}}))
    monkeypatch.setattr(probe, "judge_goal", judge)
    code = await probe._run_fidelity("http://localhost", SimpleNamespace(refresh_if_needed=lambda: None), cfg)
    attempt = json.loads((output / "bank.json").read_text())["planned"][0]
    assert bridge.await_args.args[3].model == model
    assert bool(bridge.await_args.args[4]) is directed
    assert attempt["stimuli"][1]["audible_overlap"] is directed
    assert attempt["status"] == "completed" and attempt["caller_total_usd"] is None
    assert attempt["stimuli_qualified"] == qualified
    assert [call.args[1] for call in recognition.await_args_list] == [SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT]
    assert code == int(not qualified or ending != "assistant_request")
    if qualified and ending == "assistant_request":
        assert judge.await_args.args[1] == "caller: Мужская\nassistant: Мужская"
    else:
        judge.assert_not_awaited()


@pytest.mark.parametrize("heard", ["", "Мужская стрижка стоит", "Мужская стрижка стоит 1200 рублей"])
async def test_fidelity_outcome_cannot_borrow_an_unheard_answer_from_captions(monkeypatch, tmp_path, heard):
    cfg = probe.RunConfig(
        ["lookup-correction"],
        "medium",
        1,
        False,
        False,
        None,
        CallerModel.ELEVEN_MINI,
        CallerCoach.OFF,
        tmp_path / "bank",
        False,
        True,
    )
    run = BridgeRun(
        conv=ConvResult("", "", [], end_reason="assistant_request"),
        assistant_audio_pcm=b"\x01\x01" * PCM_RATE,
        audio_frames=[
            {
                "direction": "assistant",
                "at": 3 + index * 0.04,
                "rms": 500,
                "bytes": FRAME_BYTES,
                "recording_offset_bytes": index * FRAME_BYTES,
            }
            for index in range(25)
        ],
        transcript_events=[
            {
                "type": "transcript",
                "speaker": "assistant",
                "text": "Мужская стрижка стоит 1200 рублей",
                "at": 10.0,
                "sequence": 1,
            },
        ],
    )

    async def recognize(run, speaker):
        if speaker == SpeakerEnum.CALLER:
            return [{"start": 1.0, "end": 2.0, "text": "Мужская стрижка"}]
        return (
            [
                {
                    "start": 3.0,
                    "end": 4.0,
                    "text": heard,
                    "words": [{"text": word} for word in heard.split()],
                    "pcm_start": 0,
                    "pcm_stop": len(run.assistant_audio_pcm),
                }
            ]
            if heard
            else []
        )

    async def assess(context, stimuli, utterances):
        assert json.loads(context)["assistant_speech"] == [{"start": 3.0, "end": 4.0, "text": heard}]
        return {"correction": {"met": True}}

    async def judge(goal, dialogue):
        return SimpleNamespace(model_dump=lambda: {"passed": "1200" in dialogue})

    monkeypatch.setattr(probe, "frozen_sources", lambda: {})
    monkeypatch.setattr(probe, "sources_unchanged", lambda _: True)
    monkeypatch.setattr(probe, "_setup_assistant", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(probe, "bridge_run", AsyncMock(return_value=run))
    monkeypatch.setattr(probe, "save_bridge_run", Mock())
    monkeypatch.setattr(probe, "recognize_utterances", recognize)
    assessor = AsyncMock(side_effect=assess)
    monkeypatch.setattr(probe, "assess_caller", assessor)
    monkeypatch.setattr(probe, "judge_goal", judge)
    code = await probe._run_fidelity("http://localhost", SimpleNamespace(refresh_if_needed=lambda: None), cfg)
    assert code == int("1200" not in heard)
    if not heard:
        assessor.assert_not_awaited()
