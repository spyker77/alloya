import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
import time_machine

from src.config import CONFIG
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.smart_turn import _corpus as corpus
from tests.manual.smart_turn import _corpus_assets as assets
from tests.manual.smart_turn import _el_holdout as holdout
from tests.manual.smart_turn import _holdout_diagnostics as diagnostics
from tests.manual.smart_turn.tune import policy_latency_shape


def test_durable_bank_preserves_splits_matched_seeds_and_paid_bounds():
    plan = json.loads((Path(__file__).parent / "fixtures/russian-caller-bank.json").read_bytes())
    stages = {
        stage: holdout.bank_attempts(plan, stage, {"eleven_v4": 1.0, "eleven_v4_turbo": 0.5})
        for stage in holdout.CorpusStageEnum
    }
    assert [len(stages[stage]) for stage in holdout.CorpusStageEnum] == [120, 600]
    rows = [row for stage in stages.values() for row in stage]
    assert len({row["id"] for row in rows}) == 720
    assert sum(row["reserved_credits"] for row in rows) <= holdout.BANK_MAX_CREDITS
    assert sum(row["split"] == "validation" for row in plan["cases"]) == 60
    for case in plan["cases"]:
        voiced = [row for row in rows if row["case"]["key"] == case["key"]]
        assert len(voiced) == (8 if case["turbo"] else 4)
        for voice in plan["voices"]:
            matched = [row for row in voiced if row["voice"] == voice]
            assert len({row["request"]["seed"] for row in matched}) == 1
    for change in ({"critical": []}, {"key": "../outside"}, {"complete": "yes"}, {"prefixes": ["not a prefix"]}):
        invalid = {**plan, "cases": [{**plan["cases"][0], **change}, *plan["cases"][1:]]}
        with pytest.raises(ValueError):
            holdout.bank_attempts(invalid, holdout.CorpusStageEnum.PILOT, dict.fromkeys(holdout.BANK_MODELS, 1.0))


def test_corpus_evidence_rejects_missing_facts_and_bad_timestamps():
    assert assets.critical_words("Нет, не шесть, а семь коробок", [["не шесть"], ["семь"]])
    assert not assets.critical_words("Шесть коробок", [["не шесть"], ["семь"]])
    assert not assets.critical_words("семнадцать", [["семь"]])
    assert assets.valid_timings([("семь", 500), ("коробок", 900)], 1000)
    for words in ([], [("семь", float("nan"))], [("семь", 1001)], [("семь", 500), ("коробок", 400)]):
        assert not assets.valid_timings(words, 1000)


def test_expansion_rejects_stale_pilot_verdict_before_provider_access(tmp_path, monkeypatch):
    model = tmp_path / "model.onnx"
    model.write_bytes(b"retained model")
    plan = Path(__file__).parent / "fixtures/russian-caller-bank.json"
    pilot = tmp_path / "pilot"
    pilot.mkdir()
    _manifest(pilot, [])
    manifest = {
        **holdout.load_frozen(pilot),
        "stage": "pilot",
        "eou": {"sha256": holdout.digest(model.read_bytes())},
        "plan_sha256": holdout.digest(plan.read_bytes()),
    }
    (pilot / "frozen.json").write_text(json.dumps(manifest))
    (pilot / "frozen.sha256").write_text(holdout.digest((pilot / "frozen.json").read_bytes()))
    verification = pilot / "verification"
    verification.mkdir()
    holdout.write_json(verification / "summary-1.json", {"pilot_passed": True, "frozen_sha256": "old manifest"})
    fresh = tmp_path / "expansion"
    fresh.mkdir()
    monkeypatch.setattr(holdout, "SOURCE_FILES", ())
    with pytest.raises(ValueError, match="exact plan"):
        holdout.freeze(fresh, model, plan, holdout.CorpusStageEnum.EXPANSION, pilot)
    (fresh / "verification").mkdir()
    with pytest.raises(ValueError, match="empty run"):
        holdout.freeze(fresh, model, plan, holdout.CorpusStageEnum.PILOT, None)


def test_corpus_archive_checks_every_restored_byte_and_keeps_originals(tmp_path, monkeypatch):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "master.pcm").write_bytes(b"\x12\x34" * 100)
    holdout.write_json(root / "metadata.json", {"split": "validation"})
    backup = tmp_path / "backup.tar.gz"
    assets.archive(root, backup)
    result = json.loads(backup.with_suffix(".gz.json").read_bytes())
    assert result["restore_verified"] and result["files"] == 2
    assert not result["off_device"]
    assert (root / "master.pcm").read_bytes() == b"\x12\x34" * 100
    with pytest.raises(FileExistsError):
        assets.archive(root, backup)
    monkeypatch.setattr(assets.holdout, "ROOT", root)
    with pytest.raises(ValueError, match="outside"):
        assets.archive(root, root / "nested.tar.gz")


@time_machine.travel("2026-10-07T12:00:00Z", tick=False)
def test_bank_preserves_lossless_master_before_analysis_resampling(tmp_path, monkeypatch):
    attempt = holdout.planned_attempts(1.0)[0]
    manifest = {"source": {}, "output_format": "pcm_24000", "attempts": [attempt], "budget": {"max_credits": 4000}}
    holdout.write_json(tmp_path / "frozen.json", manifest)
    (tmp_path / "frozen.sha256").write_text(holdout.digest((tmp_path / "frozen.json").read_bytes()))
    raw = np.arange(24000, dtype=np.int16).tobytes()

    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json=_quota(474))
        return httpx.Response(200, content=raw, headers={"content-type": "audio/pcm", "character-cost": "1"})

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    holdout.generate(tmp_path)
    row = holdout.attempt_results(tmp_path, manifest)[0]
    directory = tmp_path / "attempts" / row["id"]
    assert (directory / "response.bin").read_bytes() == raw
    assert row["response_sha256"] == holdout.digest(raw)
    assert len(assets.source_audio(tmp_path, row)) == 32000
    fresh = tmp_path / "reused"
    fresh.mkdir()
    holdout.write_json(fresh / "frozen.json", manifest)
    (fresh / "frozen.sha256").write_text(holdout.digest((fresh / "frozen.json").read_bytes()))
    assets.reuse(fresh, tmp_path)
    reused = holdout.attempt_results(fresh, manifest)[0]
    assert reused["cache_origin"]["root"] == str(tmp_path.resolve())
    assert assets.source_audio(fresh, reused) == assets.source_audio(tmp_path, row)
    (directory / "response.bin").write_bytes(raw[:-2])
    with pytest.raises(ValueError, match="master changed"):
        assets.source_audio(tmp_path, row)


def _quota(count):
    return {
        "status": "active",
        "character_count": count,
        "character_limit": 121000,
        "can_extend_character_limit": False,
        "allowed_to_extend_character_limit": False,
        "max_credit_limit_extension": 0,
        "current_overage": {"amount": "0", "currency": "usd"},
        "next_character_count_reset_unix": 1793444228,
    }


def _manifest(root, attempts):
    manifest = {"source": {}, "output_format": "pcm_16000", "attempts": attempts}
    holdout.write_json(root / "frozen.json", manifest)
    (root / "frozen.sha256").write_text(holdout.digest((root / "frozen.json").read_bytes()))
    return manifest


def test_default_bank_is_fresh_and_conservatively_bounded():
    rows = holdout.planned_attempts(1.0)

    assert len(rows) == 72 <= holdout.MAX_CLIPS
    assert sum(row["reserved_credits"] for row in rows) < holdout.MAX_CREDITS
    assert {row["case"]["group"] for row in rows} == set(corpus.HoldoutGroup)
    assert all(row["request"]["model_id"] == "eleven_v4" for row in rows)
    with pytest.raises(ValueError, match="ceiling"):
        holdout.planned_attempts(10.0)


def test_unknown_or_enabled_overage_and_missing_quota_fail_closed():
    for field, value in (
        ("can_extend_character_limit", True),
        ("allowed_to_extend_character_limit", None),
        ("max_credit_limit_extension", "unlimited"),
        ("character_count", None),
        ("character_limit", 480),
    ):
        quota = _quota(474) | {field: value}
        with pytest.raises(ValueError):
            holdout.require_quota(quota, 100)


@time_machine.travel("2026-10-07T12:00:00Z", tick=False)
def test_a_failed_paid_attempt_keeps_bytes_and_unstarted_slots_and_cannot_be_retried(tmp_path, monkeypatch):
    manifest = _manifest(tmp_path, holdout.planned_attempts(1.0)[:3])
    posts = []

    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json=_quota(474))
        posts.append(request)
        return httpx.Response(
            429,
            content=b"quota response",
            headers={"character-cost": "0", "request-id": "req_failed"},
        )

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    with pytest.raises(ValueError, match="no replacement retry"):
        holdout.generate(tmp_path)
    rows = holdout.attempt_results(tmp_path, manifest)
    assert [row["status"] for row in rows] == ["failed", "unstarted", "unstarted"]
    assert (tmp_path / "attempts" / rows[0]["id"] / "response.bin").read_bytes() == b"quota response"
    assert rows[0]["headers"]["request-id"] == "req_failed"
    with pytest.raises(ValueError, match="Previous failed"):
        holdout.generate(tmp_path)
    assert len(posts) == 1


@time_machine.travel("2026-10-07T12:00:00Z", tick=False)
def test_compressed_200_preserves_charge_and_bytes_without_dispatching_next_source(tmp_path, monkeypatch):
    manifest = _manifest(tmp_path, holdout.planned_attempts(1.0)[:2])
    posts = []

    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json=_quota(474))
        posts.append(request)
        return httpx.Response(200, content=b"ID3audio", headers={"content-type": "audio/mpeg", "character-cost": "3"})

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    with pytest.raises(ValueError, match="no replacement retry"):
        holdout.generate(tmp_path)
    rows = holdout.attempt_results(tmp_path, manifest)
    assert [row["status"] for row in rows] == ["failed", "unstarted"]
    assert rows[0]["charged_credits"] == 3 and len(posts) == 1
    assert (tmp_path / "attempts" / rows[0]["id"] / "response.bin").read_bytes() == b"ID3audio"
    assert not (tmp_path / "attempts" / rows[0]["id"] / "source.pcm").exists()


@time_machine.travel("2026-10-07T12:00:00Z", tick=False)
def test_cached_success_is_not_regenerated_and_bad_charge_headers_stop_spend(tmp_path, monkeypatch):
    attempts = holdout.planned_attempts(1.0)[:2]
    manifest = _manifest(tmp_path, attempts)
    posts = []

    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json=_quota(474))
        posts.append(request)
        return httpx.Response(
            200,
            content=b"\x01\x00" * 16000,
            headers={"content-type": "audio/pcm", "character-cost": "1"},
        )

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    holdout.generate(tmp_path)
    holdout.generate(tmp_path)
    assert len(posts) == 2
    assert all(row["status"] == "synthesized" for row in holdout.attempt_results(tmp_path, manifest))
    for bad in (None, "nan", "invalid", "9999"):
        directory = tmp_path / str(bad)
        directory.mkdir()
        _manifest(directory, attempts)

        def bad_reply(request, bad=bad):
            if request.method == "GET":
                return httpx.Response(200, json=_quota(474))
            headers = {"content-type": "audio/pcm"}
            if bad is not None:
                headers["character-cost"] = bad
            return httpx.Response(200, content=b"\x01\x00" * 16000, headers=headers)

        monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(bad_reply)))
        with pytest.raises(ValueError):
            holdout.generate(directory)
        assert (directory / "attempts" / attempts[0]["id"] / "response.bin").exists()
        assert not (directory / "attempts" / attempts[1]["id"]).exists()
        with pytest.raises(ValueError):
            holdout.generate(directory)


@time_machine.travel("2026-10-07T12:00:00Z", tick=False)
def test_credit_reservations_survive_lagging_quota(tmp_path, monkeypatch):
    attempts = holdout.planned_attempts(1.0)[:2]
    attempts[0]["reserved_credits"], attempts[1]["reserved_credits"] = 3000, 1100
    manifest = _manifest(tmp_path, attempts)
    posts = []

    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json=_quota(474))
        posts.append(request)
        return httpx.Response(
            200,
            content=b"\x01\x00" * 16000,
            headers={"content-type": "audio/pcm", "character-cost": "1"},
        )

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    with pytest.raises(ValueError, match="ceiling"):
        holdout.generate(tmp_path)
    assert len(posts) == 1
    assert [row["status"] for row in holdout.attempt_results(tmp_path, manifest)] == ["synthesized", "unstarted"]


def test_settlement_waits_for_quota_lag_instead_of_reporting_zero(tmp_path, monkeypatch):
    attempt = holdout.planned_attempts(1.0)[0]
    _manifest(tmp_path, [attempt])
    holdout.write_json(tmp_path / "quota-before.json", _quota(474))
    directory = tmp_path / "attempts" / attempt["id"]
    directory.mkdir(parents=True)
    holdout.write_json(directory / "result.json", {"status": "synthesized", "charged_credits": 29})
    counts = iter((474, 474, 503, 503))
    reads = []

    def reply(request):
        assert request.method == "GET"
        reads.append(request)
        return httpx.Response(200, json=_quota(next(counts)))

    monkeypatch.setattr(holdout, "client", lambda: httpx.Client(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(holdout.time, "sleep", lambda _: None)
    holdout.settle(tmp_path)
    summary = json.loads(next(tmp_path.glob("settlement-*.json")).read_text())
    assert summary["reconciled"] and summary["quota_delta"] == summary["response_charge_subtotal"] == 29
    assert len(reads) == 4


def test_unfinished_source_never_becomes_complete_and_mismatched_alignment_stays_unverified():
    audio = np.ones(16000 * 3, dtype=np.float32) * 0.1
    case = asdict(next(case for case in corpus.CALLER_HOLDOUT if case.key == "certificate"))
    words = [("мне", 300), ("нужна", 600), ("справка", 1000), ("для", 1300)]
    full = diagnostics.frozen_clips(audio, words, case)[0]
    assert full["label_verified"] and full["complete"] is False
    assert len(full["audio"]) == 20800
    for bad in ([], words[:-1], [*words[:-1], ("для", float("nan"))], [*words[:-1], ("для", 5000)]):
        full = diagnostics.frozen_clips(audio, bad, case)[0]
        assert not full["label_verified"] and full["complete"] is False
        assert len(full["audio"]) == len(audio)


def test_codec_and_changing_noise_are_reproducible_with_a_nonzero_pause_bed():
    audio = (np.sin(np.arange(16000) * 2 * np.pi * 220 / 16000) * 0.1).astype(np.float32)
    scene = np.random.default_rng(78).normal(0, 0.1, 24000 * 15).astype(np.float32)
    scenes = dict.fromkeys(("STRAFFIC", "PRESTO"), scene)
    beds = diagnostics.noise_beds(audio, scenes, "007sarah")
    other = diagnostics.noise_beds(audio, scenes, "008sarah")
    for condition in diagnostics.CONDITIONS:
        first, metadata = diagnostics.condition_audio(audio, condition, beds)
        second, repeated = diagnostics.condition_audio(audio, condition, beds)
        assert len(first) == len(audio) + diagnostics.PAUSE_SAMPLES
        assert np.array_equal(first, second) and metadata == repeated
        if condition in diagnostics.SCENES:
            changed, _ = diagnostics.condition_audio(audio, condition, other)
            assert not np.array_equal(first, changed)
            assert mixer.active_rms(first[-16000:]) > 0
            assert metadata["snr_db"] == (20.0, 5.0, 15.0)
    with pytest.raises(ValueError):
        diagnostics.condition_audio(audio, "unknown", beds)


def test_diagnostic_policy_matches_existing_simulator_at_boundaries():
    thresholds = list(CONFIG.EOU_RUNG_THRESHOLDS)
    for probabilities in ([0.98, 0.1, 0.1], thresholds, [0.1, 0.97, 0.1], [0.1, 0.1, 0.76]):
        row = diagnostics.policy_outcome(probabilities, thresholds)
        p50, p90, _ = policy_latency_shape(np.array([True]), np.array([probabilities]), tuple(thresholds), None)
        assert row["modeled_delay_ms"] == p50 == p90
    clips = [
        {
            "complete": True,
            "label_verified": True,
            "scores": {
                name: {"policy": diagnostics.policy_outcome(probabilities, thresholds), "clipped_samples": 0}
                for name in diagnostics.CONDITIONS
            },
        }
        for probabilities in ([0.98, 0.1, 0.1], [0.1, 0.1, 0.76])
    ]
    summary = diagnostics.summarize([{"status": "synthesized", "clips": clips}])
    for condition in summary["conditions"].values():
        assert condition["complete_mean_modeled_delay_ms"] == 973
        assert condition["complete_p50_modeled_delay_ms"] == condition["complete_p90_modeled_delay_ms"] == 1800


def test_cache_only_diagnosis_recovers_after_recognition_without_any_redispatch(tmp_path, monkeypatch):
    attempts = holdout.planned_attempts(1.0)[:3]
    manifest = {"source": {}, "noise": {}, "attempts": attempts, "output_format": "pcm_16000"}
    model = tmp_path / "model"
    model.write_bytes(b"retained model")
    manifest["eou"] = {
        "path": str(model),
        "sha256": holdout.digest(model.read_bytes()),
        "thresholds": list(CONFIG.EOU_RUNG_THRESHOLDS),
    }
    holdout.write_json(tmp_path / "frozen.json", manifest)
    (tmp_path / "frozen.sha256").write_text(holdout.digest((tmp_path / "frozen.json").read_bytes()))
    raw = b"\x01\x00" * 16000
    for attempt in attempts:
        target = tmp_path / "attempts" / attempt["id"]
        target.mkdir(parents=True)
        (target / "source.pcm").write_bytes(raw)
        holdout.write_json(target / "result.json", {"status": "synthesized", "pcm_sha256": holdout.digest(raw)})
    calls = []

    async def recognize(pcm):
        calls.append(pcm)
        return [
            (word, (index + 1) * 100)
            for index, word in enumerate(diagnostics.normalized_words(attempts[0]["case"]["text"]))
        ]

    def interrupt(*args):
        raise RuntimeError("interrupted after recognition persistence")

    monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "test-only")
    monkeypatch.setattr(CONFIG, "YANDEX_FOLDER_ID", "test-only")
    monkeypatch.setattr(corpus, "transcribe_words", recognize)
    monkeypatch.setattr(
        diagnostics,
        "EndOfUtteranceDetector",
        lambda model: SimpleNamespace(decide=lambda audio, threshold: SimpleNamespace(probability=0.99)),
    )
    monkeypatch.setattr(diagnostics, "CONDITIONS", ("clean-16k",))
    original = diagnostics.noise_beds
    monkeypatch.setattr(diagnostics, "noise_beds", interrupt)
    with pytest.raises(RuntimeError, match="after recognition"):
        asyncio.run(diagnostics.diagnose(tmp_path, diagnostics.DiagnosticMode.LIVE))
    cached = tmp_path / "diagnostics" / attempts[0]["id"] / "recognition.json"
    before = cached.read_bytes()
    uncertain = tmp_path / "diagnostics" / attempts[1]["id"]
    uncertain.mkdir()
    holdout.write_json(uncertain / "recognition-started.json", {"pcm_sha256": holdout.digest(calls[0])})
    monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "")
    monkeypatch.setattr(diagnostics, "noise_beds", original)
    asyncio.run(diagnostics.diagnose(tmp_path, diagnostics.DiagnosticMode.CACHE_ONLY))
    directory = next(tmp_path.glob("diagnostics-recovery-*"))
    rows = json.loads((directory / "results.json").read_text())
    assert len(calls) == 1 and cached.read_bytes() == before
    assert [row["recognition_status"] for row in rows] == ["completed", "uncertain", "unstarted"]
    assert rows[0]["clips"][0]["label_verified"] and "scores" in rows[0]["clips"][0]
    assert not rows[1]["clips"][0]["label_verified"] and not rows[2]["clips"][0]["label_verified"]
    assert json.loads((directory / "summary.json").read_text())["planned_sources"] == 3
    instrument = json.loads((directory / "instrument.json").read_text())
    assert instrument["analysis_kind"] == "derivative" and instrument["original_source_sha256"] == manifest["source"]
    with pytest.raises(ValueError, match="input changed"):
        diagnostics.cached_recognition(uncertain, rows[1], b"wrong cached input")
    monkeypatch.setattr(diagnostics, "QUIET_GAIN_DB", 0.0)
    with pytest.raises(ValueError, match="configuration changed"):
        asyncio.run(diagnostics.diagnose(tmp_path, diagnostics.DiagnosticMode.CACHE_ONLY))
    assert len(calls) == 1


def test_engine_screen_drives_resumed_pcm_and_records_invalidated_scores():
    audio = (np.sin(np.arange(16000 * 4) * 2 * np.pi * 220 / 16000) * 0.1).astype(np.float32)
    ranges = [(5120, 16000), (17280, 32000)]
    inputs = []

    def score(pcm):
        inputs.append(pcm)
        return 0.99

    original = CONFIG.EOU_RUNG_THRESHOLDS
    trace = diagnostics.engine_trace(audio, ranges, (0.97, 0.96, 0.90), True, 0, score)
    assert inputs and any(any(pcm) for pcm in inputs)
    assert trace["ignored_scores"] == 1
    assert trace["missing_scripted_speech_bytes"] == 0
    assert trace["commits_before_continuation"] == 0
    assert len(trace["commits"]) == 1
    assert original == CONFIG.EOU_RUNG_THRESHOLDS


def _cached_conversation_result(kind):
    runner = diagnostics.conversations
    first_turn, first_reply = {
        diagnostics.ConversationCheckEnum.ACCOUNT: (
            "Подскажите, где можно посмотреть счета за прошлый месяц?",
            "Счета в личном кабинете",
        ),
        diagnostics.ConversationCheckEnum.SURNAME: ("Фамилия не Лукина, а Лунёва.", "Не Лукина, а Лунёва"),
        diagnostics.ConversationCheckEnum.DIGITS: ("Код не восемь ноль, а семь ноль.", "Код семь ноль"),
    }[kind]
    turns = [
        first_turn,
        "Теперь другой вопрос: где получить чек?",
        "Заказ отменять не надо. Как его забрать?",
    ]
    return runner.RunResult(
        sent_turns=3,
        terminal_received=True,
        playback_complete=True,
        audio_bytes=30,
        turn_audio_bytes=[10, 10, 10],
        transcript=[*(("user", text) for text in turns), ("assistant", first_reply)],
        continuation_windows=[(1.0, 2.0)],
        playback_frames=[
            {"at": 1.5, "duration": 0.04, "audible": False},
            {"at": 2.5, "duration": 0.04, "audible": True},
        ],
        turn_replies=[[first_reply], ["Чек в личном кабинете"], ["Заказ можно забрать на Тверской, дом 12"]],
        events=[
            {"type": "transcript", "speaker": "user", "caller_turn": index, "sequence": index, "text": text}
            for index, text in enumerate(turns)
        ],
    )


def test_cached_conversation_outcomes_reject_overlap_fragmentation_and_old_values():
    runner = diagnostics.conversations
    result = _cached_conversation_result(diagnostics.ConversationCheckEnum.SURNAME)
    scenario = runner.Scenario(
        "cached",
        ("CA-01",),
        [text for speaker, text in result.transcript if speaker == "user"],
        "correction preserved",
        lambda row: diagnostics.conversation_check(diagnostics.ConversationCheckEnum.SURNAME, row),
    )
    assert runner.score(scenario, result)[0]
    result.turn_replies[0] = ["Лунёва, а не Лукина"]
    assert runner.score(scenario, result)[0]
    result.playback_frames[0]["audible"] = True
    assert not runner.score(scenario, result)[0]
    result.playback_frames[0]["at"] = 0.98
    assert not runner.score(scenario, result)[0]
    result.playback_frames[0]["audible"] = False
    for wrong in ("Фамилия Лукина", "Не Лунёва, а Лукина"):
        result.turn_replies[0] = [wrong]
        assert not runner.score(scenario, result)[0]
    result.turn_replies[0] = ["Фамилия Лунёва"]
    result.turn_replies[1] = ["Чек не в личном кабинете"]
    assert not runner.score(scenario, result)[0]
    result.turn_replies[1] = ["В личном кабинете чека нет"]
    assert not runner.score(scenario, result)[0]
    result.turn_replies[1] = ["Чек в личном кабинете"]
    result.turn_replies[2] = ["Я отменила заказ. Забрать его можно на Тверской, дом 12"]
    assert not runner.score(scenario, result)[0]
    result.turn_replies[2] = ["Заказ не отменён. Забрать его можно на Тверской, дом 12"]
    assert runner.score(scenario, result)[0]
    result.events.append(
        {
            "type": "transcript",
            "speaker": "user",
            "caller_turn": 0,
            "sequence": 99,
            "text": "отдельный фрагмент",
        }
    )
    assert not runner.score(scenario, result)[0]


def test_cached_conversation_fact_denials_fail_at_scenario_entry():
    kind = diagnostics.ConversationCheckEnum.ACCOUNT
    result = _cached_conversation_result(kind)
    scenario = diagnostics.conversations.Scenario(
        "cached-facts",
        ("CA-01",),
        [text for speaker, text in result.transcript if speaker == "user"],
        "fixture facts remain affirmative",
        lambda row: diagnostics.conversation_check(kind, row),
    )
    assert diagnostics.conversations.score(scenario, result)[0]
    for index, text in (
        (0, "Счёт недоступен в личном кабинете"),
        (1, "Чек недоступен в личном кабинете"),
        (2, "Заказ выдаётся не на Тверской 12"),
    ):
        previous = result.turn_replies[index]
        result.turn_replies[index] = [text]
        assert not diagnostics.conversations.score(scenario, result)[0], text
        result.turn_replies[index] = previous
    result.turn_replies[1] = ["Скидки недоступны. Чек в личном кабинете"]
    result.turn_replies[2] = ["Заказ не отменён. Забрать его можно на Тверской, дом 12"]
    assert diagnostics.conversations.score(scenario, result)[0]


def test_cached_conversation_corrections_use_affirmed_values_at_entry():
    for kind, accepted, rejected, lost_correction in (
        (
            diagnostics.ConversationCheckEnum.DIGITS,
            (
                "Не восемь ноль, а семь ноль",
                "Не 80, а 70",
                "Код семьдесят",
                "70, а не 80",
                "Код70. 80—неверное значение",
                "80—неверное значение. Код70",
                "Код70 — правильное значение. 80 — не правильное значение",
                "Код семь ноль; восемь ноль — неверное значение",
            ),
            (
                "Не семь ноль, а восемь ноль",
                "Не 70, а 80",
                "Код не 70",
                "80, а не 70",
                "Код80. 70—неверное значение",
                "Код70—неверное значение",
                "Код70 — не правильное значение",
                "Код70, код80",
                "Код170",
                "Код700",
            ),
            "Код не семь ноль, а восемь ноль",
        ),
        (
            diagnostics.ConversationCheckEnum.SURNAME,
            (
                "Не Лукина, а Лунёва",
                "Лунёва, а не Лукина",
                "Лунёва. Лукина — неверная фамилия",
                "Лукина — неверная фамилия. Лунёва",
            ),
            (
                "Фамилия Лукина",
                "Не Лунёва, а Лукина",
                "Фамилия не Лунёва",
                "Лукина. Лунёва — неверная фамилия",
                "Лунёва — неверная фамилия",
            ),
            "Фамилия не Лунёва, а Лукина",
        ),
    ):
        result = _cached_conversation_result(kind)
        passed, reason = diagnostics.conversation_check(kind, result)
        assert passed, (kind, reason)
        for text in accepted:
            result.turn_replies[0] = [text]
            passed, reason = diagnostics.conversation_check(kind, result)
            assert passed, (kind, text, reason)
        for text in rejected:
            result.turn_replies[0] = [text]
            passed, reason = diagnostics.conversation_check(kind, result)
            assert not passed and reason.startswith("First reply failed"), (kind, text, reason)
        result = _cached_conversation_result(kind)
        result.events[0]["text"] = lost_correction
        result.transcript[0] = ("user", lost_correction)
        passed, reason = diagnostics.conversation_check(kind, result)
        assert not passed and reason == "The critical caller correction or question was lost", (kind, reason)


def test_cached_conversation_order_claims_use_local_negation_at_entry():
    for kind in diagnostics.ConversationCheckEnum:
        result = _cached_conversation_result(kind)
        for claim in (
            "Заказ не отменён",
            "Заказ не был отменён",
            "Заказ не будет отменён",
            "Я не отменила заказ",
            "Я не отменяю заказ",
        ):
            text = f"{claim}. Забрать можно на Тверской,12"
            result.turn_replies[2] = [text]
            passed, reason = diagnostics.conversation_check(kind, result)
            assert passed, (kind, text, reason)
        for claim in (
            "Заказ отменён",
            "Заказ был отменён",
            "Я отменила заказ",
            "Я отменяю заказ",
            "Я отменю заказ",
            "Не волнуйтесь, я отменяю заказ",
            "Заказ не был отменён. Я отменяю заказ",
            "Я отменяю заказ. Заказ не был отменён",
            "Заказ отменён неверно",
        ):
            text = f"{claim}. Забрать можно на Тверской,12"
            result.turn_replies[2] = [text]
            passed, reason = diagnostics.conversation_check(kind, result)
            assert not passed and reason == "Reply denies the fixture fact or claims the order was cancelled", (
                kind,
                text,
                reason,
            )
