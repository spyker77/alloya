import json
import re
import time
import wave
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path

import numpy as np

from src.ai.eou.detector import EndOfUtteranceDetector
from src.config import CONFIG
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers import caller_turn_engine as turns
from src.handlers.call_helpers.caller_vad import CallerVad, VadEvent
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_EXTENSION_MS,
    CALL_VAD_SILENCE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
)
from src.handlers.call_helpers.pcm_audio import resample_pcm16
from src.schemas.assistant import AssistantCreate
from tests.manual import _conversation_runner as conversations
from tests.manual._speechkit_probe import to_wav
from tests.manual._spoken import spoken_values
from tests.manual._voice_sound import normalized_words, word_distance
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.smart_turn import _corpus as corpus
from tests.manual.smart_turn import _el_holdout as holdout

INFERENCE_ASSUMPTION_MS = 86
PAUSE_SAMPLES = corpus.SAMPLE_RATE * (CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS) // 1000
QUIET_GAIN_DB = -12.0
CONDITIONS = ("clean-16k", "g711-8k", "street-changing-g711", "cafe-changing-g711")
SCENES = {"street-changing-g711": "STRAFFIC", "cafe-changing-g711": "PRESTO"}
SNR_LEVELS_DB = (20.0, 5.0, 15.0)
SCREEN_FRAME_MS = 20
SCREEN_PAUSES_MS = (80, 120, 800, 1100, 1900)
SCREEN_LEAD_MS = 320
SCREEN_TAIL_MS = 2200
CONVERSATION_SELECTION = (
    ("009george", "prefix0", "g711-8k", 800, "account"),
    ("009george", "prefix0", "g711-8k", 1100, "account"),
    ("009george", "prefix0", "g711-8k", 1900, "account"),
    ("009george", "prefix0", "cafe-changing-g711", 1100, "account"),
    ("003george", "prefix0", "clean-16k", 1100, "surname"),
    ("018sarah", "prefix0", "g711-8k", 1900, "digits"),
)
CONVERSATION_POLICY = (
    "Ты сотрудник сервисного центра. Клиент обсуждает уже существующий заказ, новые заказы не оформляй. "
    "Счёт за прошлый месяц и чек доступны в личном кабинете. Заказ можно забрать на улице Тверской, дом 12. "
    "В текущем разговоре первоначально названы фамилия Лукина и код восемь ноль. "
    "Если клиент исправляет фамилию или код, кратко повтори новое значение. "
    "Если клиент заговорил о счёте за прошлый месяц, сообщи, где его найти. "
    "Сведения существуют только в этом разговоре: не утверждай, что изменил их в системе. "
    "При смене темы отвечай на текущий вопрос. Заказ не отменяй. Отвечай кратко и по существу"
)


class DiagnosticMode(StrEnum):
    LIVE = "live"
    CACHE_ONLY = "cache-only"


class ConversationCheckEnum(StrEnum):
    ACCOUNT = "account"
    SURNAME = "surname"
    DIGITS = "digits"


def cached_variants(root: Path, directory: Path) -> tuple[dict, list[dict], dict]:
    manifest = holdout.load_frozen(root)
    diagnostic_sources(root, manifest, DiagnosticMode.CACHE_ONLY)
    if not directory.resolve().is_relative_to(root.resolve()):
        raise ValueError("Diagnostics must belong to the retained corpus")
    instrument = json.loads((directory / "instrument.json").read_bytes())
    if instrument["eou"] != manifest["eou"] or instrument["quiet_gain_db"] != QUIET_GAIN_DB:
        raise ValueError("Cached diagnostic configuration changed")
    rows = json.loads((directory / "results.json").read_bytes())
    attempts = holdout.attempt_results(root, manifest)
    if [row["id"] for row in rows] != [row["id"] for row in attempts]:
        raise ValueError("Diagnostic source denominator changed")
    variants = {}
    for row, attempt in zip(rows, attempts, strict=True):
        if any(row[key] != attempt[key] for key in ("id", "case", "voice", "status")):
            raise ValueError("Diagnostic attempt identity changed")
        if attempt["status"] != "synthesized":
            continue
        raw = (root / "attempts" / row["id"] / "source.pcm").read_bytes()
        if holdout.digest(raw) != attempt["pcm_sha256"]:
            raise ValueError("Cached source audio changed")
        audio = mixer.pcm_to_float(raw)
        if row["case"]["group"] == corpus.HoldoutGroup.QUIET:
            audio *= 10 ** (QUIET_GAIN_DB / 20)
        recognition = cached_recognition(root / "diagnostics" / row["id"], row, mixer.float_to_pcm(audio))
        if row.get("recognition") != recognition.get("recognition"):
            raise ValueError("Cached recognition changed")
        expected = frozen_clips(audio, recognition.get("recognition", {}).get("words", []), row["case"])
        if len(row["clips"]) != len(expected):
            raise ValueError("Diagnostic clip denominator changed")
        for clip, original in zip(row["clips"], expected, strict=True):
            if any(clip[key] != original[key] for key in ("key", "complete", "label_verified")):
                raise ValueError("Cached label changed")
            if "audio" not in original:
                if "scores" in clip:
                    raise ValueError("Unavailable prefix acquired scores")
                continue
            samples = np.load(directory / "clips" / clip["file"], allow_pickle=False)
            if holdout.digest(samples.tobytes()) != clip["source_sha256"] or not np.array_equal(
                samples, original["audio"]
            ):
                raise ValueError("Cached clip audio changed")
            for condition in CONDITIONS:
                score = clip["scores"][condition]
                transformed = np.load(directory / row["id"] / f"{clip['key']}-{condition}.npy", allow_pickle=False)
                if holdout.digest(transformed.tobytes()) != score["audio_sha256"]:
                    raise ValueError("Cached variant audio changed")
                probabilities = np.asarray(score["probabilities"])
                if (
                    len(transformed) != len(samples) + PAUSE_SAMPLES
                    or transformed.ndim != 1
                    or not np.isfinite(transformed).all()
                    or len(probabilities) != len(manifest["eou"]["thresholds"])
                    or not np.isfinite(probabilities).all()
                    or np.any((probabilities < 0) | (probabilities > 1))
                    or score["policy"] != policy_outcome(score["probabilities"], manifest["eou"]["thresholds"])
                ):
                    raise ValueError("Cached score configuration changed")
                variants[row["id"], clip["key"], condition] = (transformed, len(samples))
    return manifest, rows, variants


def engine_trace(
    audio: np.ndarray,
    speech_ranges: list[tuple[int, int]],
    thresholds: tuple[float, ...],
    echo_free_input: bool,
    own_speech_ms: int,
    score_audio: Callable[[bytes], float],
) -> dict:
    now = [0.0]
    engine = turns.CallerTurnEngine(lambda: now[0], echo_free_input, False)
    vad = CallerVad()
    pending = []
    events, forwarded, expected = [], [], []
    step = corpus.SAMPLE_RATE * SCREEN_FRAME_MS // 1000
    pcm = mixer.float_to_pcm(audio)
    original_thresholds = CONFIG.EOU_RUNG_THRESHOLDS
    CONFIG.EOU_RUNG_THRESHOLDS = thresholds

    def consume(intents):
        for intent in intents:
            if isinstance(intent, turns.ForwardCallerAudio):
                forwarded.extend(intent.frames)
                continue
            if isinstance(intent, turns.ScoreEndpoint):
                window = b"".join(intent.frames)
                probability = score_audio(window)
                pending.append((now[0] + INFERENCE_ASSUMPTION_MS / 1000, intent, probability))
                events.append(
                    {
                        "type": "score_requested",
                        "at_ms": round(now[0] * 1000, 3),
                        "score_id": intent.score_id,
                        "rung": intent.rung,
                        "threshold": intent.threshold,
                        "probability": probability,
                        "pcm_sha256": holdout.digest(window),
                    }
                )
                continue
            row = {"type": type(intent).__name__, "at_ms": round(now[0] * 1000, 3), **asdict(intent)}
            if isinstance(intent, turns.CommitCallerTurn):
                row.update(
                    {
                        "forwarded_bytes": sum(map(len, forwarded)),
                        "forwarded_sha256": holdout.digest(b"".join(forwarded)),
                    }
                )
            events.append(row)
            if isinstance(intent, turns.StopSelfSpeech):
                consume(engine.self_speech_finished())

    def scores_until(at):
        while pending and min(row[0] for row in pending) <= at + 1e-9:
            due, intent, probability = min(pending, key=lambda row: row[0])
            pending.remove((due, intent, probability))
            now[0] = due
            events.append(
                {
                    "type": "score_returned",
                    "at_ms": round(due * 1000, 3),
                    "score_id": intent.score_id,
                    "accepted": engine.score_in_flight == intent.score_id,
                }
            )
            consume(engine.endpoint_scored(intent.score_id, probability > intent.threshold, probability))

    try:
        if own_speech_ms:
            engine.self_speech_started()
        for stop in range(step, len(audio) + step, step):
            start, stop = stop - step, min(stop, len(audio))
            at = stop / corpus.SAMPLE_RATE
            scores_until(at)
            now[0] = at
            if own_speech_ms and engine.own_speech_open and at >= own_speech_ms / 1000:
                consume(engine.self_speech_finished())
            frame = pcm[start * 2 : stop * 2]
            speaking = any(start < end and stop > begin for begin, end in speech_ranges)
            if speaking:
                expected.append(frame)
            consume(engine.caller_audio(frame, corpus.SAMPLE_RATE))
            event = vad.observe(speaking, SCREEN_FRAME_MS)
            if event is not None:
                events.append({"type": "vad", "at_ms": round(at * 1000, 3), "event": event})
                match event:
                    case VadEvent.SPEECH_STARTED:
                        consume(engine.voice_started())
                    case VadEvent.SILENCE_STARTED:
                        consume(engine.silence_began())
                    case VadEvent.SPEECH_ENDED:
                        consume(engine.voice_ended())
                    case _:
                        raise ValueError("Unknown VAD edge")
            consume(engine.tick())
        scores_until(now[0] + INFERENCE_ASSUMPTION_MS / 1000)
        missing = Counter(expected) - Counter(forwarded)
        commits = [row for row in events if row["type"] == "CommitCallerTurn"]
        resumes = [row for row in events if row["type"] == "CallerResumedAfterCommit"]
        boundary = speech_ranges[1][0] / corpus.SAMPLE_RATE * 1000 if len(speech_ranges) > 1 else None
        return {
            "events": events,
            "commits": commits,
            "resumes": resumes,
            "commits_before_continuation": sum(row["at_ms"] < boundary for row in commits)
            if boundary is not None
            else None,
            "missing_scripted_speech_bytes": sum(len(frame) * count for frame, count in missing.items()),
            "forwarded_sha256": holdout.digest(b"".join(forwarded)),
            "final_state": engine.state,
            "provisional_pending": engine.provisional_pending,
            "ignored_scores": sum(row["type"] == "score_returned" and not row["accepted"] for row in events),
        }
    finally:
        CONFIG.EOU_RUNG_THRESHOLDS = original_thresholds


def screen(root: Path, directory: Path, output: Path, candidate: tuple[float, ...], score_cache: Path | None) -> None:
    manifest, rows, variants = cached_variants(root, directory)
    shipping = tuple(manifest["eou"]["thresholds"])
    if len(candidate) != len(shipping) or any(not 0 < value < 0.991 for value in candidate):
        raise ValueError("Candidate must retain the frozen rung count and valid thresholds")
    model = Path(manifest["eou"]["path"])
    if holdout.digest(model.read_bytes()) != manifest["eou"]["sha256"]:
        raise ValueError("EOU model changed")
    output.mkdir()
    source_names = (
        *holdout.SOURCE_FILES,
        "src/handlers/call_helpers/caller_vad.py",
        "tests/manual/_conversation_runner.py",
        "tests/manual/_caller_bridge.py",
        "tests/manual/_caller_stream.py",
        "tests/manual/_web_call.py",
        "tests/manual/_spoken.py",
    )
    source = {name: holdout.digest((holdout.BACKEND_ROOT / name).read_bytes()) for name in source_names}
    for name in source:
        target = output / "source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((holdout.BACKEND_ROOT / name).read_bytes())
    holdout.write_json(
        output / "instrument.json",
        {
            "at": holdout.utc_now(),
            "kind": "offline-real-caller-engine-scripted-vad",
            "corpus": str(root.resolve()),
            "diagnostics": str(directory.resolve()),
            "frozen_sha256": holdout.digest((root / "frozen.json").read_bytes()),
            "diagnostics_sha256": holdout.digest((directory / "results.json").read_bytes()),
            "source": source,
            "eou": manifest["eou"],
            "shipping": shipping,
            "candidate": candidate,
            "pause_ms": SCREEN_PAUSES_MS,
            "frame_ms": SCREEN_FRAME_MS,
            "inference_assumption_ms": INFERENCE_ASSUMPTION_MS,
            "activity": "Scripted clip/prefix intervals through real CallerVad; no acoustic APM/Silero admission",
            "reply": "No provider or control plane; no request spacing, ASR, patience, text rejoin or audible answer",
            "talk_over": "Four-second injected-speech ownership, no far-end audio; provisional commits remain unconfirmed",
            "padding": "100 ms zeros after the 1800 ms retained pause bed for the 1900 ms case; 400 ms zeros after the retained terminal bed",
            "score_cache": str(score_cache.resolve()) if score_cache is not None else None,
        },
    )
    policies = {"shipping": shipping, "candidate": candidate}
    classification = {}
    for name, thresholds in policies.items():
        modified = json.loads(json.dumps(rows))
        for row in modified:
            for clip in row.get("clips", []):
                for score in clip.get("scores", {}).values():
                    score["policy"] = policy_outcome(score["probabilities"], list(thresholds))
        classification[name] = summarize(modified)
    holdout.write_json(output / "classification.json", classification)
    detector = EndOfUtteranceDetector(model)
    scores = {}
    if score_cache is not None:
        cached_instrument = json.loads((score_cache / "instrument.json").read_bytes())
        if cached_instrument["eou"]["sha256"] != manifest["eou"]["sha256"] or any(
            cached_instrument["source"][name] != source[name]
            for name in ("src/ai/eou/detector.py", "src/ai/eou/whisper_features.py")
        ):
            raise ValueError("Screen score cache model changed")
        scores = json.loads((score_cache / "scores.json").read_bytes())
        if any(len(key) != 64 or not np.isfinite(value) or not 0 <= value <= 1 for key, value in scores.items()):
            raise ValueError("Invalid screen score cache")
    initial_scores = len(scores)

    def score_audio(pcm):
        key = holdout.digest(pcm)
        if key not in scores:
            scores[key] = detector.decide(mixer.pcm_to_float(pcm), shipping[0]).probability
        return scores[key]

    traces = output / "traces"
    traces.mkdir()
    inputs = output / "inputs"
    inputs.mkdir()
    outcomes, cases = [], []
    lead = corpus.SAMPLE_RATE * SCREEN_LEAD_MS // 1000
    tail = corpus.SAMPLE_RATE * SCREEN_TAIL_MS // 1000
    for row in rows:
        for clip in row.get("clips", []):
            if "scores" not in clip:
                continue
            pauses = SCREEN_PAUSES_MS if clip["key"] != "full" and clip["label_verified"] else (0,)
            for condition in CONDITIONS:
                audio, length = variants[row["id"], clip["key"], condition]
                full, full_length = variants[row["id"], "full", condition]
                for pause in pauses:
                    gap = corpus.SAMPLE_RATE * pause // 1000
                    remainder = full[length:full_length] if pause else np.empty(0, dtype=audio.dtype)
                    first = audio[: length + gap]
                    first = np.pad(first, (0, max(0, length + gap - len(first))))
                    ending = full[full_length : full_length + tail]
                    ending = np.pad(ending, (0, tail - len(ending)))
                    joined = np.concatenate((np.zeros(lead, dtype=np.float32), first, remainder, ending))
                    speech = [(lead, lead + length)]
                    if pause:
                        speech.append((lead + length + gap, lead + length + gap + len(remainder)))
                    key = f"{row['id']}-{clip['key']}-{condition}-{pause}ms"
                    (inputs / f"{key}.wav").write_bytes(to_wav(mixer.float_to_pcm(joined), 1, corpus.SAMPLE_RATE))
                    cases.append(
                        {
                            "id": key,
                            "source_id": row["id"],
                            "case": row["case"],
                            "clip": clip["key"],
                            "label_verified": clip["label_verified"],
                            "complete": clip["complete"],
                            "condition": condition,
                            "pause_ms": pause,
                            "speech_ranges_16k": speech,
                            "pcm_sha256": holdout.digest(mixer.float_to_pcm(joined)),
                            "prefix_audio_sha256": clip["scores"][condition]["audio_sha256"],
                            "full_audio_sha256": next(item for item in row["clips"] if item["key"] == "full")["scores"][
                                condition
                            ]["audio_sha256"],
                            "continuation": "Same full-source conditioned remainder; prefix uses its own frozen noise bed"
                            if pause
                            else None,
                        }
                    )
                    modes = (0, 4000) if row["case"]["group"] == corpus.HoldoutGroup.QUIET and not pause else (0,)
                    for own_ms in modes:
                        for echo_free in (True, False):
                            for policy, thresholds in policies.items():
                                result = engine_trace(joined, speech, thresholds, echo_free, own_ms, score_audio)
                                name = f"{key}-{own_ms}-{echo_free}-{policy}"
                                holdout.write_json(traces / f"{name}.json", result)
                                outcomes.append(
                                    {
                                        "id": name,
                                        "input": key,
                                        "condition": condition,
                                        "policy": policy,
                                        "echo_free_input": echo_free,
                                        "own_speech_ms": own_ms,
                                        "label_verified": clip["label_verified"],
                                        "complete": clip["complete"],
                                        "pause_ms": pause,
                                        **{key: value for key, value in result.items() if key != "events"},
                                    }
                                )
            print(f"Screened {row['id']} {clip['key']}", flush=True)
    holdout.write_json(output / "cases.json", cases)
    holdout.write_json(output / "scores.json", scores)
    holdout.write_json(output / "results.json", outcomes)
    holdout.write_json(
        output / "summary.json",
        {
            "inputs": len(cases),
            "engine_traces": len(outcomes),
            "unique_local_scores": len(scores),
            "new_local_inferences": len(scores) - initial_scores,
            "verified_complete_clips": sum(
                clip["complete"] and clip["label_verified"] for row in rows for clip in row.get("clips", [])
            ),
            "verified_unfinished_clips": sum(
                not clip["complete"] and clip["label_verified"] for row in rows for clip in row.get("clips", [])
            ),
            "unverified_scored_clips": sum(
                not clip["label_verified"] and "scores" in clip for row in rows for clip in row.get("clips", [])
            ),
            "unavailable_prefixes": sum("scores" not in clip for row in rows for clip in row.get("clips", [])),
            "missing_scripted_speech_traces": [row["id"] for row in outcomes if row["missing_scripted_speech_bytes"]],
            "ignored_score_returns": sum(row["ignored_scores"] for row in outcomes),
        },
    )
    if any(holdout.digest((holdout.BACKEND_ROOT / name).read_bytes()) != expected for name, expected in source.items()):
        raise ValueError("Screen source changed during execution; retained result is invalid")


def prepare_conversations(root: Path, directory: Path, screened: Path, output: Path) -> None:
    manifest, rows, _variants = cached_variants(root, directory)
    instrument = json.loads((screened / "instrument.json").read_bytes())
    if instrument["frozen_sha256"] != holdout.digest((root / "frozen.json").read_bytes()) or instrument[
        "diagnostics_sha256"
    ] != holdout.digest((directory / "results.json").read_bytes()):
        raise ValueError("Screen belongs to another corpus or diagnostic cache")
    cases = {row["id"]: row for row in json.loads((screened / "cases.json").read_bytes())}
    by_id = {row["id"]: row for row in rows}
    output.mkdir()
    planned = []
    for source, clip, condition, pause, check in CONVERSATION_SELECTION:
        key = f"{source}-{clip}-{condition}-{pause}ms"
        voice = by_id[source]["voice"]
        input_ids = (key, f"020{voice}-full-{condition}-0ms", f"023{voice}-full-{condition}-0ms")
        recordings, texts = [], []
        for index, identity in enumerate(input_ids):
            case = cases[identity]
            if not case["label_verified"]:
                raise ValueError("An unverified label cannot enter the conversation bank")
            with wave.open(str(screened / "inputs" / f"{identity}.wav"), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, corpus.SAMPLE_RATE):
                    raise ValueError("Screen input format changed")
                pcm = wav.readframes(wav.getnframes())
            if holdout.digest(pcm) != case["pcm_sha256"]:
                raise ValueError("Screen input audio changed")
            pcm24 = resample_pcm16(pcm, corpus.SAMPLE_RATE, conversations.PCM_RATE)
            filename = f"{key}-turn{index}.wav"
            (output / filename).write_bytes(to_wav(pcm24, 1, conversations.PCM_RATE))
            ranges = case["speech_ranges_16k"]
            window = (
                (ranges[0][1] / corpus.SAMPLE_RATE, ranges[1][1] / corpus.SAMPLE_RATE) if case["pause_ms"] else None
            )
            recordings.append(
                {"path": filename, "pcm_sha256": holdout.digest(pcm24), "source": case, "continuation_window": window}
            )
            texts.append(case["case"]["text"])
        planned.append(
            {
                "key": key,
                "scenario_ids": ["CA-01", "CA-05", "CA-07", "CA-53"],
                "turns": texts,
                "check": check,
                "recordings": recordings,
            }
        )
    holdout.write_json(
        output / "bank.json",
        {
            "version": "cached-caller-conversations-1",
            "frozen_sha256": instrument["frozen_sha256"],
            "corpus_git_head": manifest["git_head"],
            "screen": str(screened.resolve()),
            "screen_instrument_sha256": holdout.digest((screened / "instrument.json").read_bytes()),
            "source_sha256": holdout.digest(Path(__file__).read_bytes()),
            "fixture": {
                "system_prompt": CONVERSATION_POLICY,
                "voice": "sofia",
                "first_message": "",
                "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
                "enabled_builtin_tools": [],
                "enabled_integration_connection_ids": [],
                "enabled_mcp_connection_ids": [],
                "recording_enabled": False,
            },
            "cases": planned,
            "planned_calls_per_arm_repeat": len(planned),
            "limitations": [
                "Synthetic cached caller audio; browser transport only",
                "G.711/noise are synthetic conditions, not carrier capability or physical PSTN",
                "No tool execution; fixture-specific facts and correction checks",
                "Threshold arm belongs to the served backend; client does not change defaults",
            ],
        },
    )


def _unnegated_mentions(text: str, pattern: str) -> list[tuple[str, str]]:
    mentions = []
    for clause in re.split(r"[.!?;,\n]+", text.casefold().replace("ё", "е")):
        matches = list(re.finditer(pattern, clause))
        for index, match in enumerate(matches):
            before = clause[matches[index - 1].end() if index else 0 : match.start()]
            after = clause[match.end() : matches[index + 1].start() if index + 1 < len(matches) else len(clause)]
            if not re.search(r"\b(?:не|вместо)(?:\s+(?:был[аио]?|были|будет|будут))?\s*$", before):
                mentions.append((match.group(), after))
    return mentions


def _last_affirmed(text: str, pattern: str) -> str | None:
    affirmed = [
        value
        for value, after in _unnegated_mentions(text, pattern)
        if not re.match(
            r"\s*(?:[—–:-]\s*)?(?:это\s+)?(?:(?:неверн|неправильн|ошибочн)\w*|не\s+(?:верн|правильн)\w*)\b",
            after,
        )
    ]
    return affirmed[-1] if affirmed else None


def _corrected_code(text: str) -> bool:
    code = _last_affirmed(
        text,
        r"(?<!\d)(?:70|80|7\W+0|8\W+0)(?!\w)|\b(?:семьдесят|восемьдесят|семь\W+ноль|восемь\W+ноль)\b",
    )
    return code is not None and bool(re.fullmatch(r"70|семьдесят|семь\W+ноль|7\W+0", code))


def conversation_check(kind: ConversationCheckEnum, result: conversations.RunResult) -> tuple[bool, str]:
    if not result.continuation_windows or not result.playback_frames:
        return False, "Continuation or paced playback evidence unavailable"
    overlap = any(
        frame["audible"] and frame["at"] < end and frame["at"] + frame["duration"] > begin
        for begin, end in result.continuation_windows
        for frame in result.playback_frames
    )
    if overlap:
        return False, "Assistant audio played during the inserted pause or continuation"
    caller_rows = [
        event
        for event in conversations.fold_transcript_events(result.events)
        if event["type"] == "transcript" and event.get("speaker") == "user"
    ]
    if any(sum(event.get("caller_turn") == index for event in caller_rows) != 1 for index in range(3)):
        return False, "The continuation or another caller turn did not settle into one canonical row"
    caller_texts = [
        next(row["text"] for row in caller_rows if row["caller_turn"] == index).casefold().replace("ё", "е")
        for index in range(3)
    ]
    if "заказ отменять не надо" not in " ".join(normalized_words(caller_texts[2])):
        return False, "Caller order-cancellation negation was lost"
    first = " ".join(result.turn_replies[0]).casefold().replace("ё", "е") if result.turn_replies else ""
    match kind:
        case ConversationCheckEnum.ACCOUNT:
            expected = "личн" in first and "кабинет" in first
            preserved = "счета за прошлый месяц" in " ".join(normalized_words(caller_texts[0]))
        case ConversationCheckEnum.SURNAME:
            expected = _last_affirmed(first, r"\b(?:лукина|лунева)\b") == "лунева"
            preserved = _last_affirmed(caller_texts[0], r"\b(?:лукина|лунева)\b") == "лунева"
        case ConversationCheckEnum.DIGITS:
            expected = _corrected_code(first)
            preserved = _corrected_code(caller_texts[0]) and "не" in normalized_words(caller_texts[0])
        case _:
            raise ValueError("Unknown cached conversation check")
    if not preserved:
        return False, "The critical caller correction or question was lost"
    if not expected:
        return False, f"First reply failed the {kind} outcome: {first!r}"
    receipt = " ".join(result.turn_replies[1]).casefold() if len(result.turn_replies) > 1 else ""
    pickup = " ".join(result.turn_replies[2]).casefold() if len(result.turn_replies) > 2 else ""
    if not ("личн" in receipt and "кабинет" in receipt and "тверск" in pickup and 12 in spoken_values(pickup)):
        return False, f"Topic switch or preserved order failed: {receipt!r}, {pickup!r}"
    if (
        any(
            re.search(r"\bне\s+(?:(?:в|через|из)\s+)?(?:личн\w*|кабинет\w*)", text)
            for text in (first if kind == "account" else "", receipt)
        )
        or re.search(r"\bчек\w*\s+нет\b|\bнет\s+чек\w*\b", receipt)
        or any(
            re.search(r"\bнедоступ\w*\b", clause)
            for text in (first if kind is ConversationCheckEnum.ACCOUNT else "", receipt)
            for clause in re.split(r"[.!?;,\n]+", text)
            if "кабинет" in clause
        )
        or re.search(r"\bне\s+на\s+тверск\w*", pickup)
        or re.search(r"(?:нельзя|невозможно).{0,20}забрать", pickup)
        or _unnegated_mentions(
            pickup,
            r"\bотмен(?:я(?:ю|ешь|ет|ем|ете|ют)|ил[аио]?|или|ен[аоы]?|ю|ишь|ит|им|ите|ят)\b",
        )
    ):
        return False, "Reply denies the fixture fact or claims the order was cancelled"
    return True, "Continuation heard in full, latest correction/facts answered, receipt and order pickup completed"


def conversation_cases(path: Path) -> tuple[list[conversations.Scenario], dict]:
    bank = json.loads(path.read_bytes())
    if bank["version"] != "cached-caller-conversations-1":
        raise ValueError("Unknown cached caller bank")
    AssistantCreate.model_validate({"name": "EOU cached caller holdout", **bank["fixture"]})
    scenarios = []
    for row in bank["cases"]:
        kind = ConversationCheckEnum(row["check"])
        if len(row["turns"]) != 3 or len(row["recordings"]) != 3:
            raise ValueError("Cached caller journey requires three turns")
        recordings = []
        for turn in row["recordings"]:
            recording = (path.parent / turn["path"]).resolve()
            if not recording.is_relative_to(path.parent.resolve()) or not turn["source"]["label_verified"]:
                raise ValueError("Invalid cached caller recording")
            recordings.append(
                conversations.RecordedCallerTurn(
                    recording,
                    turn["pcm_sha256"],
                    tuple(turn["continuation_window"]) if turn["continuation_window"] else None,
                )
            )
        scenario = conversations.Scenario(
            row["key"],
            tuple(row["scenario_ids"]),
            row["turns"],
            "No heard audio during pause/continuation; corrected fact, receipt and pickup answers",
            lambda result, kind=kind: conversation_check(kind, result),
            tuple(recordings),
        )
        conversations.recorded_clips(scenario)
        scenarios.append(scenario)
    return scenarios, bank["fixture"]


def diagnostic_sources(root: Path, manifest: dict, mode: DiagnosticMode) -> dict:
    if mode == DiagnosticMode.LIVE:
        holdout.require_source(manifest)
    elif mode == DiagnosticMode.CACHE_ONLY:
        for name, expected in manifest["source"].items():
            if holdout.digest((root / "source" / name).read_bytes()) != expected:
                raise ValueError("Frozen source snapshot changed")
    else:
        raise ValueError("Unknown diagnostic mode")
    actual = {name: holdout.digest((holdout.BACKEND_ROOT / name).read_bytes()) for name in holdout.SOURCE_FILES}
    return {
        "analysis_kind": "derivative" if mode == DiagnosticMode.CACHE_ONLY else "frozen-live",
        "original_source_sha256": manifest["source"],
        "analysis_source_sha256": actual,
        "changed_source_files": sorted(
            name
            for name in actual.keys() | manifest["source"].keys()
            if actual.get(name) != manifest["source"].get(name)
        ),
    }


def cached_recognition(cache: Path, row: dict, pcm: bytes) -> dict:
    started = cache / "recognition-started.json"
    result = cache / "recognition.json"
    if not started.exists():
        if result.exists():
            raise ValueError("Recognition cache has no dispatch record")
        return {"recognition_status": "unstarted"}
    started_raw = started.read_bytes()
    if json.loads(started_raw)["pcm_sha256"] != holdout.digest(pcm):
        raise ValueError("Recognition cache input changed")
    if not result.exists():
        return {"recognition_status": "uncertain", "recognition_start_sha256": holdout.digest(started_raw)}
    result_raw = result.read_bytes()
    saved = json.loads(result_raw)
    if any(saved[key] != row[key] for key in ("id", "case", "voice", "status")):
        raise ValueError("Recognition cache identity changed")
    if ("recognition" in saved) == ("recognition_error" in saved):
        raise ValueError("Recognition cache outcome unavailable")
    return {
        **{key: saved[key] for key in ("recognition", "recognition_error") if key in saved},
        "recognition_status": "completed" if "recognition" in saved else "failed",
        "recognition_start_sha256": holdout.digest(started_raw),
        "recognition_cache_sha256": holdout.digest(result_raw),
    }


def frozen_clips(audio: np.ndarray, words: list[tuple[str, float]], case: dict) -> list[dict]:
    expected = normalized_words(case["text"])
    heard = normalized_words(" ".join(word for word, _ in words))
    times = np.asarray([end for _, end in words])
    verified = bool(
        heard == expected
        and len(times)
        and np.isfinite(times).all()
        and times[0] > 0
        and np.all(np.diff(times) > 0)
        and times[-1] <= len(audio) * 1000 / corpus.SAMPLE_RATE
    )
    rows = [
        {
            "key": "full",
            "complete": case["complete"],
            "label_verified": verified,
            "audio": corpus.cut_at(audio, float(times[-1])) if verified else audio,
        }
    ]
    for index, prefix in enumerate(case["prefixes"]):
        matches = [
            end
            for stop, (_, end) in enumerate(words, 1)
            if normalized_words(" ".join(word for word, _ in words[:stop])) == normalized_words(prefix)
        ]
        row = {"key": f"prefix{index}", "complete": False, "label_verified": False, "prefix": prefix}
        if verified and len(matches) == 1 and matches[0] >= corpus.MIN_PREFIX_MS:
            row.update({"label_verified": True, "audio": corpus.cut_at(audio, matches[0])})
        else:
            row["error"] = "Recognition/timestamp boundary unavailable; prefix was not guessed"
        rows.append(row)
    return rows


def noise_beds(audio: np.ndarray, scenes: dict[str, np.ndarray], key: str) -> dict[str, mixer.Bed]:
    parent = mixer.resample(audio, corpus.SAMPLE_RATE, mixer.RATE)
    seconds = (len(audio) + PAUSE_SAMPLES) / corpus.SAMPLE_RATE
    return {
        name: mixer.build_bed(
            scene,
            mixer.active_rms(parent),
            SNR_LEVELS_DB[0],
            seconds,
            f"el-holdout:{key}:{name}",
            mixer.CodecEnum.WIDEBAND,
        )
        for name, scene in scenes.items()
    }


def condition_audio(audio: np.ndarray, condition: str, beds: dict[str, mixer.Bed]) -> tuple[np.ndarray, dict]:
    if condition not in CONDITIONS:
        raise ValueError("Unknown condition")
    with_pause = np.pad(audio, (0, PAUSE_SAMPLES))
    if condition == "clean-16k":
        result = mixer.pcm_to_float(mixer.float_to_pcm(with_pause * mixer.LINE_GAIN))
        return result, {
            "condition": condition,
            "line_gain": mixer.LINE_GAIN,
            "clipped_samples": int(np.count_nonzero(np.abs(with_pause * mixer.LINE_GAIN) > 1)),
            "audio_sha256": holdout.digest(result.tobytes()),
        }
    wide = mixer.resample(with_pause, corpus.SAMPLE_RATE, mixer.RATE)
    metadata = {"condition": condition, "line_gain": mixer.LINE_GAIN, "clipped_samples": 0}
    if condition in SCENES:
        scene = SCENES[condition]
        background = mixer.fit_length(beds[scene].samples, len(wide))
        third = max(1, int(len(audio) * mixer.RATE / corpus.SAMPLE_RATE) // 3)
        boundaries = (0, third, 2 * third, len(wide))
        gain = np.ones(len(wide), dtype=np.float32)
        for index, snr in enumerate(SNR_LEVELS_DB):
            gain[boundaries[index] : boundaries[index + 1]] = 10 ** ((SNR_LEVELS_DB[0] - snr) / 20)
        fade = min(mixer.RATE * mixer.FADE_MS // 1000, third)
        for boundary in boundaries[1:-1]:
            gain[boundary : boundary + fade] = np.linspace(
                gain[boundary - 1],
                gain[min(boundary + fade, len(gain) - 1)],
                fade,
                dtype=np.float32,
            )
        wide += background * gain
        metadata.update(
            {
                "scene": scene,
                "snr_db": SNR_LEVELS_DB,
                "transition_samples_24k": boundaries[1:-1],
                "fade_ms": mixer.FADE_MS,
            }
        )
    wide *= mixer.LINE_GAIN
    metadata["clipped_samples"] = int(np.count_nonzero(np.abs(wide) > 1))
    actual = mixer.pcm_to_float(mixer.float_to_pcm(mixer.through_codec(wide, mixer.CodecEnum.G711)))
    result = mixer.fit_length(mixer.resample(actual, mixer.RATE, corpus.SAMPLE_RATE), len(with_pause))
    metadata["audio_sha256"] = holdout.digest(result.tobytes())
    return result, metadata


def policy_outcome(probabilities: list[float], thresholds: list[float]) -> dict:
    first = next(
        (
            rung
            for rung, (probability, threshold) in enumerate(zip(probabilities, thresholds, strict=True))
            if probability > threshold
        ),
        None,
    )
    extended = probabilities[-1] < thresholds[-1]
    delay = (
        max(
            MANUAL_ENDPOINT_SILENCE_MS,
            MANUAL_SPECULATIVE_SILENCE_MS + first * MANUAL_MISSED_ENDPOINT_RESCORE_MS + INFERENCE_ASSUMPTION_MS,
        )
        if first is not None
        else CALL_VAD_SILENCE_MS + extended * CALL_VAD_SILENCE_EXTENSION_MS
    )
    return {"first_rung": first, "cap": first is None, "modeled_delay_ms": delay}


def summarize(rows: list[dict]) -> dict:
    counts = Counter(row["status"] for row in rows)
    conditions = {}
    for name in CONDITIONS:
        eligible = [
            clip["scores"][name] | {"complete": clip["complete"]}
            for row in rows
            for clip in row.get("clips", [])
            if clip["label_verified"] and "scores" in clip
        ]
        complete = [row for row in eligible if row["complete"]]
        partial = [row for row in eligible if not row["complete"]]
        conditions[name] = {
            "verified_complete": len(complete),
            "verified_partial": len(partial),
            "partial_model_closes": sum(not row["policy"]["cap"] for row in partial),
            "complete_caps": sum(row["policy"]["cap"] for row in complete),
            "complete_mean_modeled_delay_ms": float(np.mean([row["policy"]["modeled_delay_ms"] for row in complete]))
            if complete
            else None,
            "complete_p50_modeled_delay_ms": float(
                np.percentile([row["policy"]["modeled_delay_ms"] for row in complete], 50, method="higher")
            )
            if complete
            else None,
            "complete_p90_modeled_delay_ms": float(
                np.percentile([row["policy"]["modeled_delay_ms"] for row in complete], 90, method="higher")
            )
            if complete
            else None,
            "complete_rung_counts": {
                str(rung): sum(row["policy"]["first_rung"] == rung for row in complete) for rung in (0, 1, 2, None)
            },
            "clipped_samples": sum(
                clip["scores"][name]["clipped_samples"]
                for row in rows
                for clip in row.get("clips", [])
                if "scores" in clip
            ),
        }
    return {
        "planned_sources": len(rows),
        "source_status_counts": dict(counts),
        "recognition_exact": sum(row.get("recognition", {}).get("exact", False) for row in rows),
        "recognition_status_counts": dict(Counter(row.get("recognition_status", "unstarted") for row in rows)),
        "recognition_mismatches": [
            row["id"] for row in rows if "recognition" in row and not row["recognition"]["exact"]
        ],
        "conditions": conditions,
    }


async def diagnose(root: Path, mode: DiagnosticMode) -> None:
    manifest = holdout.load_frozen(root)
    sources = diagnostic_sources(root, manifest, mode)
    if mode == DiagnosticMode.LIVE and (not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID):
        raise ValueError("Recognition credentials unavailable")
    model = Path(manifest["eou"]["path"])
    if holdout.digest(model.read_bytes()) != manifest["eou"]["sha256"]:
        raise ValueError("EOU model changed")
    thresholds = manifest["eou"]["thresholds"]
    if list(CONFIG.EOU_RUNG_THRESHOLDS) != thresholds:
        raise ValueError("EOU configuration changed")
    detector = EndOfUtteranceDetector(model)
    scenes = {}
    for name, source in manifest["noise"].items():
        archive = Path(source["path"])
        if holdout.digest(archive.read_bytes()) != source["sha256"]:
            raise ValueError("Noise source changed")
        scenes[name] = mixer.load_scene(archive.parent, name)
    cache = root / "diagnostics"
    if mode == DiagnosticMode.CACHE_ONLY and not cache.is_dir():
        raise ValueError("Recognition cache unavailable")
    cache_instrument = None
    if mode == DiagnosticMode.CACHE_ONLY:
        if manifest.get("analysis_format", manifest["output_format"]) != f"pcm_{corpus.SAMPLE_RATE}":
            raise ValueError("Cached sample rate changed")
        cache_instrument = (cache / "instrument.json").read_bytes()
        recorded = json.loads(cache_instrument)
        if (
            recorded["eou"] != manifest["eou"]
            or recorded["noise_snr_db"] != list(SNR_LEVELS_DB)
            or recorded["quiet_gain_db"] != QUIET_GAIN_DB
            or recorded["inference_assumption_ms"] != INFERENCE_ASSUMPTION_MS
        ):
            raise ValueError("Cached diagnostic configuration changed")
    directory = cache if mode == DiagnosticMode.LIVE else root / f"diagnostics-recovery-{time.time_ns()}"
    directory.mkdir()
    holdout.write_json(
        directory / "instrument.json",
        {
            "at": holdout.utc_now(),
            "mode": mode,
            **sources,
            "recognition_cache": str(cache) if mode == DiagnosticMode.CACHE_ONLY else None,
            "recognition_instrument_sha256": holdout.digest(cache_instrument) if cache_instrument is not None else None,
            "frozen_sha256": holdout.digest((root / "frozen.json").read_bytes()),
            "source_sha256": holdout.digest(Path(__file__).read_bytes()),
            "eou": manifest["eou"],
            "stt": recorded["stt"]
            if mode == DiagnosticMode.CACHE_ONLY
            else {
                "provider": "yandex_speechkit",
                "owner": "_corpus.py:stt_handle",
                "model": "SDK default general recognition",
                "language": "ru-RU",
                "normalization": False,
                "timeout_seconds": corpus.STT_TIMEOUT_SECONDS,
                "replacement_retries": 0,
            },
            "noise_snr_db": SNR_LEVELS_DB,
            "conditions": CONDITIONS,
            "quiet_gain_db": QUIET_GAIN_DB,
            "inference_assumption_ms": INFERENCE_ASSUMPTION_MS,
        },
    )
    clips_dir = directory / "clips"
    clips_dir.mkdir()
    clip_manifest, results = [], []
    for attempt in holdout.attempt_results(root, manifest):
        row = {"id": attempt["id"], "case": attempt["case"], "voice": attempt["voice"], "status": attempt["status"]}
        target = directory / attempt["id"]
        target.mkdir()
        if attempt["status"] == "synthesized":
            raw = (root / "attempts" / attempt["id"] / "source.pcm").read_bytes()
            if holdout.digest(raw) != attempt["pcm_sha256"]:
                raise ValueError("Cached source audio changed")
            audio = mixer.pcm_to_float(raw)
            if attempt["case"]["group"] == corpus.HoldoutGroup.QUIET:
                audio *= 10 ** (QUIET_GAIN_DB / 20)
            pcm = mixer.float_to_pcm(audio)
            (target / "clean.wav").write_bytes(to_wav(pcm, 1, corpus.SAMPLE_RATE))
            words = []
            if mode == DiagnosticMode.CACHE_ONLY:
                row.update(cached_recognition(cache / attempt["id"], row, pcm))
                words = row.get("recognition", {}).get("words", [])
            else:
                holdout.write_json(
                    target / "recognition-started.json", {"at": holdout.utc_now(), "pcm_sha256": holdout.digest(pcm)}
                )
                try:
                    words = await corpus.transcribe_words(pcm)
                    heard = " ".join(word for word, _ in words)
                    row["recognition"] = {
                        "words": words,
                        "heard": heard,
                        "exact": normalized_words(heard) == normalized_words(attempt["case"]["text"]),
                        "script_word_distance": word_distance(attempt["case"]["text"], heard),
                    }
                    row["recognition_status"] = "completed"
                except Exception as exc:
                    row["recognition_error"] = type(exc).__name__
                    row["recognition_status"] = "failed"
            holdout.write_json(target / "recognition.json", {"at": holdout.utc_now(), **row})
            beds = noise_beds(audio, scenes, attempt["id"])
            row["noise_seeds"] = {
                name: {
                    "key": f"el-holdout:{attempt['id']}:{name}",
                    "offset_samples_24k": mixer.deterministic_offset(
                        f"el-holdout:{attempt['id']}:{name}", max(len(scene) - len(beds[name].samples), 0)
                    ),
                    "bed_sha256": holdout.digest(beds[name].samples.tobytes()),
                }
                for name, scene in scenes.items()
            }
            row["clips"] = frozen_clips(audio, words, attempt["case"])
            for clip in row["clips"]:
                samples = clip.pop("audio", None)
                if samples is None:
                    continue
                file = f"{attempt['id']}-{clip['key']}.npy"
                np.save(clips_dir / file, samples)
                clip.update(
                    {
                        "file": file,
                        "seconds": len(samples) / corpus.SAMPLE_RATE,
                        "source_sha256": holdout.digest(samples.tobytes()),
                        "scores": {},
                    }
                )
                if clip["label_verified"]:
                    clip_manifest.append({key: clip[key] for key in ("file", "complete", "seconds", "source_sha256")})
                for name in CONDITIONS:
                    transformed, metadata = condition_audio(samples, name, beds)
                    np.save(target / f"{clip['key']}-{name}.npy", transformed)
                    (target / f"{clip['key']}-{name}.wav").write_bytes(
                        to_wav(mixer.float_to_pcm(transformed), 1, corpus.SAMPLE_RATE)
                    )
                    probabilities = []
                    for rung, threshold in enumerate(thresholds):
                        lead_ms = MANUAL_SPECULATIVE_SILENCE_MS + rung * MANUAL_MISSED_ENDPOINT_RESCORE_MS
                        boundary = len(samples) + corpus.SAMPLE_RATE * lead_ms // 1000
                        probabilities.append(detector.decide(transformed[:boundary], threshold).probability)
                    clip["scores"][name] = {
                        **metadata,
                        "probabilities": probabilities,
                        "policy": policy_outcome(probabilities, thresholds),
                    }
        holdout.write_json(target / "result.json", row)
        results.append(row)
        print(
            f"{row['id']}: {row['status']}, recognition_exact={row.get('recognition', {}).get('exact', 'unknown')}",
            flush=True,
        )
    holdout.write_json(corpus.manifest_path(clips_dir), clip_manifest)
    holdout.write_json(directory / "results.json", results)
    holdout.write_json(directory / "summary.json", summarize(results))
