import argparse
import asyncio
import base64
import importlib
import json
import random
import subprocess
import sys
import time
import wave
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np
import websockets

from src.config import CONFIG
from src.enums.assistant import VOICE_AMPLUA_COMPATIBILITY, YandexVoiceEnum
from src.infrastructure.speechkit import BufferedSynthesisUsage, close_speechkit_channels, synthesize_timed_line
from src.utils.time_utils import utcnow

from ._caller_stream import (
    FRAME_BYTES,
    FRAME_MS,
    LIVE_WS_URL,
    CallerCoach,
    CallerModel,
    live_caller_cost,
    live_session_start,
)
from ._judge import AUDIO_JUDGE_MODEL, AUDIO_JUDGE_VERSION, AUDIO_RATING_FIELDS, AudioJudgeError, judge_audio
from ._provider_socket import BASELINE_REALTIME_MODEL, BASELINE_REPLY_DELAY_MS, build_yandex_session_update
from ._voice_sound import (
    CASES,
    PROSODY_VERSION,
    RATE,
    SETTINGS,
    VoiceCase,
    VoiceLane,
    acoustics,
    fingerprint,
    flatten_pitch,
    phone_audio,
    speech_excerpt,
    wav_bytes,
    word_distance,
)

TIMEOUT = 40.0
LIVE_CAPTURE_SECONDS = 22.0
LIVE_CLOSE_SECONDS = 10.0
MAX_AUDIO_BYTES = RATE * 2 * 45
ASSESSMENT_CONCURRENCY = 2
CATALOG_CASE = VoiceCase(
    "catalog",
    "Клиент только что позвонил.",
    "Добро пожаловать. Чем могу помочь сегодня?",
    "Короткое приветствие.",
)
SOURCE_FILES = (
    "tests/manual/bench_voice_amplua.py",
    "tests/manual/_voice_sound.py",
    "tests/manual/_judge.py",
    "tests/manual/_caller_stream.py",
    "tests/manual/_speechkit_probe.py",
    "tests/manual/_provider_socket.py",
    "src/infrastructure/speechkit.py",
    "src/handlers/call_helpers/pcm_audio.py",
    "src/enums/assistant.py",
    "src/ai/prompt_assembler.py",
)


def source_identity() -> dict:
    root = Path(__file__).resolve().parents[2]
    return {name: fingerprint((root / name).read_bytes()) for name in SOURCE_FILES}


def write_json(path: Path, value) -> None:
    with path.open("x") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)


def instruction(case: VoiceCase) -> str:
    return (
        "Ты — русскоязычный ИИ-ассистент. Это синтетическая проверка звучания, без настоящих действий. "
        "После команды начать произнеси ровно один ответ дословно и затем молчи. "
        "Не произноси описание контекста и режиссёрские указания. Не добавляй слова, смех и междометия. "
        f"Контекст: {case.context}\nПодача: {case.delivery}\nОтвет: {case.reply}"
    )


def observe_audio(row: dict, pcm: bytearray, event: dict, started: float) -> None:
    at = time.monotonic() - started
    audio_event = event.get("type") in {"response.output_audio.delta", "session.output_audio.delta"}
    clean = {key: value for key, value in event.items() if key != "delta" or not audio_event}
    if audio_event:
        chunk = base64.b64decode(event["delta"], validate=True)
        if len(chunk) % 2 or len(pcm) + len(chunk) > MAX_AUDIO_BYTES:
            raise ValueError("Invalid or excessive provider audio")
        clean.update(bytes=len(chunk), offset=len(pcm))
        if chunk:
            row.setdefault("first_packet_s", at)
            if np.max(np.abs(np.frombuffer(chunk, dtype="<i2").astype(np.int32))) > 184:
                row.setdefault("first_non_silent_packet_s", at)
        pcm.extend(chunk)
    row["events"].append({**clean, "at": at})


async def capture(case: VoiceCase, lane: VoiceLane, voice: str, role: str, trigger: bytes) -> tuple[dict, bytes]:
    row = {"lane": lane.value, "voice": voice, "role": role, "error": None, "events": [], "cost_usd": None}
    pcm = bytearray()
    started = time.monotonic()
    try:
        async with asyncio.timeout(TIMEOUT):
            if lane is VoiceLane.SPEECHKIT:
                row["request_s"] = time.monotonic() - started
                speech = await synthesize_timed_line(
                    case.reply,
                    voice,
                    role,
                    RATE,
                    TIMEOUT - 1,
                    BufferedSynthesisUsage(),
                )
                pcm.extend(speech.data)
                row["buffer_ready_s"] = time.monotonic() - started
                row["words"] = [asdict(word) for word in speech.words]
                row["status"] = "completed"
            elif lane is VoiceLane.REALTIME:
                url = (
                    "wss://ai.api.cloud.yandex.net/v1/realtime?model="
                    f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{BASELINE_REALTIME_MODEL}/latest"
                )
                async with websockets.connect(
                    url,
                    additional_headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
                    max_size=4 * 1024**2,
                ) as ws:
                    await ws.send(
                        json.dumps(
                            build_yandex_session_update(
                                voice,
                                role,
                                instruction(case),
                                [],
                                None,
                                True,
                            )
                        )
                    )
                    while True:
                        event = json.loads(await ws.recv())
                        observe_audio(row, pcm, event, started)
                        if event["type"] == "error":
                            raise RuntimeError(json.dumps(event["error"]))
                        if event["type"] == "session.updated":
                            break
                    if trigger:
                        await send_trigger(ws, trigger, row, started, False)
                        await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                        await asyncio.sleep(BASELINE_REPLY_DELAY_MS / 1000)
                    else:
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": "Начинай. Произнеси только указанный ответ.",
                                            },
                                        ],
                                    },
                                }
                            )
                        )
                    row["request_s"] = time.monotonic() - started
                    await ws.send(json.dumps({"type": "response.create"}))
                    async for raw in ws:
                        event = json.loads(raw)
                        observe_audio(row, pcm, event, started)
                        if event["type"] == "error":
                            raise RuntimeError(json.dumps(event["error"]))
                        if event["type"] == "response.done":
                            row["status"] = event["response"]["status"]
                            row["usage"] = event["response"].get("usage")
                            break
            elif lane is VoiceLane.LIVE:
                async with websockets.connect(
                    LIVE_WS_URL,
                    additional_headers={"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"},
                    max_size=4 * 1024**2,
                ) as ws:
                    await ws.send(json.dumps(live_session_start(instruction(case), voice, CallerCoach.OFF)))
                    while True:
                        event = json.loads(await ws.recv())
                        observe_audio(row, pcm, event, started)
                        if event["type"] == "error":
                            raise RuntimeError(json.dumps(event["error"]))
                        if event["type"] == "session.started":
                            break

                    if not trigger:
                        raise ValueError("Live requires the frozen spoken trigger")
                    row["request_s"] = time.monotonic() - started

                    async def feed_silence() -> None:
                        await send_trigger(ws, trigger, row, started, True)
                        silence = base64.b64encode(bytes(FRAME_BYTES)).decode()
                        clock = time.monotonic()
                        index = 0
                        while True:
                            await ws.send(json.dumps({"type": "session.input_audio.append", "audio": silence}))
                            index += 1
                            await asyncio.sleep(max(0, clock + index * FRAME_MS / 1000 - time.monotonic()))

                    feeder = asyncio.create_task(feed_silence())
                    try:
                        deadline = time.monotonic() + LIVE_CAPTURE_SECONDS
                        while time.monotonic() < deadline:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), max(0.001, deadline - time.monotonic()))
                            except TimeoutError:
                                break
                            event = json.loads(raw)
                            observe_audio(row, pcm, event, started)
                            if event["type"] in {
                                "error",
                                "session.delegation.created",
                                "response.event",
                                "session.closed",
                            }:
                                raise RuntimeError(f"Unexpected Live event: {event['type']}")
                    finally:
                        feeder.cancel()
                        await asyncio.gather(feeder, return_exceptions=True)
                        await ws.send(json.dumps({"type": "session.close"}))
                        async with asyncio.timeout(LIVE_CLOSE_SECONDS):
                            while True:
                                event = json.loads(await ws.recv())
                                observe_audio(row, pcm, event, started)
                                if event["type"] == "session.closed":
                                    break
                    row["cost_usd"] = live_caller_cost(row["events"])
                    row["status"] = "window_closed"
                    if row["cost_usd"] is None:
                        raise RuntimeError("Missing final Live metering")
            else:
                raise ValueError(f"Unknown voice lane: {lane}")
        if not pcm or row.get("status") not in {"completed", "window_closed"}:
            raise RuntimeError(f"No completed capture: {row.get('status')}")
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["wall_s"] = time.monotonic() - started
    if lane is VoiceLane.LIVE:
        row["cost_usd"] = live_caller_cost(row["events"])
    if not row["error"] and (not pcm or np.max(np.abs(np.frombuffer(pcm, dtype="<i2").astype(np.int32))) <= 184):
        row["error"] = "No audible speech captured"
    row["pcm_sha256"] = fingerprint(bytes(pcm))
    row["audio_s"] = len(pcm) / (RATE * 2)
    return row, bytes(pcm)


async def send_trigger(ws, trigger: bytes, row: dict, started: float, live: bool) -> None:
    clock = time.monotonic()
    row["input_start_s"] = clock - started
    for offset in range(0, len(trigger), FRAME_BYTES):
        await ws.send(
            json.dumps(
                {
                    "type": "session.input_audio.append" if live else "input_audio_buffer.append",
                    "audio": base64.b64encode(trigger[offset : offset + FRAME_BYTES]).decode(),
                }
            )
        )
        until = clock + min(offset + FRAME_BYTES, len(trigger)) / (RATE * 2)
        await asyncio.sleep(max(0, until - time.monotonic()))
    row["input_end_s"] = time.monotonic() - started


def planned_attempts(cases: tuple[VoiceCase, ...], arms: list[dict], repeats: int) -> list[dict]:
    attempts = []
    for repeat in range(repeats):
        for i, case in enumerate(cases):
            shift = (i + repeat) % len(arms)
            order = arms[shift:] + arms[:shift]
            if repeat % 2:
                order = list(reversed(order))
            attempts.extend({"case": case.key, "repeat": repeat + 1, **arm} for arm in order)
    return attempts


async def collect(args: argparse.Namespace) -> int:
    if args.suite == "prosody":
        cases = tuple(case for case in CASES if not args.only or case.key in args.only)
        if args.only and set(args.only) - {case.key for case in CASES}:
            raise ValueError("Unknown case")
        settings = SETTINGS
        lanes = (VoiceLane.REALTIME, VoiceLane.SPEECHKIT)
    else:
        cases = (CATALOG_CASE,)
        voices = [YandexVoiceEnum(voice) for voice in args.voices] if args.voices else list(YandexVoiceEnum)
        settings = tuple(
            (voice.value, role.value) for voice in voices for role in sorted(VOICE_AMPLUA_COMPATIBILITY[voice])
        )
        lanes = (VoiceLane.REALTIME,)
    arms = [{"lane": lane.value, "voice": voice, "role": role} for lane in lanes for voice, role in settings]
    if args.live_reference:
        arms.append({"lane": VoiceLane.LIVE.value, "voice": "marin", "role": "reference"})
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "version": PROSODY_VERSION,
        "created_at": utcnow().isoformat(),
        "sources": source_identity(),
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cases": [asdict(case) for case in cases],
        "attempts": planned_attempts(cases, arms, args.repeats),
        "realtime_model": BASELINE_REALTIME_MODEL,
        "live_model": CallerModel.LIVE.value if args.live_reference else None,
        "speechkit": "UtteranceSynthesis v3",
        "transport": "contextual readings with a frozen spoken trigger; no microphone, handler or PSTN",
        "trigger": "Начинайте, пожалуйста.; SpeechKit LiveTTS denis/neutral; PCM24",
        "manual_reply_delay_ms": BASELINE_REPLY_DELAY_MS,
        "live_window_s": LIVE_CAPTURE_SECONDS,
        "audio_judge": AUDIO_JUDGE_MODEL,
        "judge_version": AUDIO_JUDGE_VERSION,
        "limitations": "Fixed wording, not adaptive conversation; provider audio and request clocks, not caller-heard latency",
    }
    write_json(args.output / "manifest.json", manifest)
    source_root = Path(__file__).resolve().parents[2]
    for name in SOURCE_FILES:
        snapshot = args.output / "sources" / name
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes((source_root / name).read_bytes())
    failures = 0
    try:
        trigger = b""
        if args.suite == "prosody":
            trigger = (
                await synthesize_timed_line(
                    "Начинайте, пожалуйста.",
                    "denis",
                    "neutral",
                    RATE,
                    TIMEOUT,
                    BufferedSynthesisUsage(),
                )
            ).data
            (args.output / "trigger.wav").write_bytes(wav_bytes(trigger, RATE))
        write_json(args.output / "trigger.json", {"pcm_sha256": fingerprint(trigger)})
        for index, attempt in enumerate(manifest["attempts"]):
            if source_identity() != manifest["sources"]:
                raise RuntimeError("Measured source changed; unstarted attempts remain in manifest")
            case = next(case for case in cases if case.key == attempt["case"])
            path = args.output / f"{index:03d}-{case.key}-{attempt['lane']}-{attempt['voice']}-{attempt['role']}"
            path.mkdir()
            row, pcm = await capture(case, VoiceLane(attempt["lane"]), attempt["voice"], attempt["role"], trigger)
            if pcm:
                (path / "clean.wav").write_bytes(wav_bytes(pcm, RATE))
            row["attempt"] = attempt
            write_json(path / "result.json", row)
            failures += bool(row["error"])
            print(f"{index + 1}/{len(manifest['attempts'])} {path.name}: {row['error'] or row['status']}", flush=True)
        if source_identity() != manifest["sources"]:
            raise RuntimeError("Measured source changed during final capture")
    finally:
        await close_speechkit_channels()
    return int(bool(failures))


def retained_attempts(output: Path, manifest: dict) -> list[tuple[Path, dict, dict | None]]:
    rows = []
    for index, attempt in enumerate(manifest["attempts"]):
        path = output / f"{index:03d}-{attempt['case']}-{attempt['lane']}-{attempt['voice']}-{attempt['role']}"
        result = json.loads((path / "result.json").read_text()) if (path / "result.json").exists() else None
        rows.append((path, attempt, result))
    return rows


async def prepare(args: argparse.Namespace) -> int:
    praat = importlib.import_module("parselmouth")
    manifest = json.loads((args.output / "manifest.json").read_text())
    if source_identity() != manifest["sources"]:
        raise RuntimeError("Source differs from collection")
    write_json(
        args.output / "preparation.json",
        {
            "parselmouth": praat.__version__,
            "praat": praat.PRAAT_VERSION,
            "ffmpeg": subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0],
            "level_matching": "none; native output retained; judge levels are a possible confound",
            "telephone": "300–3400 Hz FFmpeg bandpass, 8 kHz, G.711 mu-law roundtrip; not PSTN",
            "excerpt": "outer silence only, 250 ms padding; internal pauses preserved",
        },
    )
    failures = 0
    for path, _, result in retained_attempts(args.output, manifest):
        if result is None or not (path / "clean.wav").exists():
            failures += 1
            continue
        report = {}
        try:
            with wave.open(str(path / "clean.wav"), "rb") as wav:
                pcm = wav.readframes(wav.getnframes())
            if fingerprint(pcm) != result["pcm_sha256"]:
                raise ValueError("Capture hash mismatch")
            phone = phone_audio(pcm)
            (path / "phone.wav").write_bytes(wav_bytes(phone, 8000))
            report["acoustics"] = {"clean": acoustics(pcm, RATE), "phone": acoustics(phone, 8000)}
            report["judge_excerpts"] = {}
            for condition, audio, rate in (("clean", pcm, RATE), ("phone", phone, 8000)):
                excerpt, start, end = speech_excerpt(audio, rate)
                (path / f"{condition}-speech.wav").write_bytes(wav_bytes(excerpt, rate))
                report["judge_excerpts"][condition] = {
                    "start_s": start,
                    "end_s": end,
                    "pcm_sha256": fingerprint(excerpt),
                }
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
            failures += 1
        write_json(path / "prepared.json", report)
    return int(bool(failures))


def evaluation_root(args: argparse.Namespace) -> Path:
    if Path(args.label).name != args.label or args.label in {".", ".."}:
        raise ValueError("Evaluation label must be a directory name")
    return args.output / "evaluations" / args.label


def freeze_evaluation(args: argparse.Namespace) -> Path:
    root = evaluation_root(args)
    root.mkdir(parents=True, exist_ok=True)
    provenance = {
        "capture_manifest_sha256": fingerprint((args.output / "manifest.json").read_bytes()),
        "model": AUDIO_JUDGE_MODEL,
        "version": AUDIO_JUDGE_VERSION,
        "sources": source_identity(),
        "concurrency": ASSESSMENT_CONCURRENCY,
    }
    path = root / "source.json"
    if path.exists():
        if json.loads(path.read_text()) != provenance:
            raise RuntimeError("Evaluation source changed; retain this run and use another label")
    else:
        write_json(path, provenance)
        source_root = Path(__file__).resolve().parents[2]
        for name in SOURCE_FILES:
            destination = root / "sources" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((source_root / name).read_bytes())
    return root


def judge_failure(exc: Exception) -> dict:
    report = {"error": f"{type(exc).__name__}: {exc}"}
    if isinstance(exc, AudioJudgeError):
        report.update(provider=exc.provider, protocol=exc.protocol)
    return report


async def assess(args: argparse.Namespace) -> int:
    manifest = json.loads((args.output / "manifest.json").read_text())
    destination = freeze_evaluation(args) / "assessment"
    destination.mkdir(exist_ok=False)
    cases = {case["key"]: VoiceCase(**case) for case in manifest["cases"] if not args.only or case["key"] in args.only}
    if args.only and set(args.only) - set(cases):
        raise ValueError("Unknown assessment case")
    rows = retained_attempts(args.output, manifest)
    jobs = [
        (case_key, repeat, condition)
        for case_key in cases
        for repeat in sorted({attempt["repeat"] for _, attempt, _ in rows if attempt["case"] == case_key})
        for condition in ("clean", "phone")
    ]
    write_json(destination.parent / "plan.json", {"jobs": jobs, "cases": list(cases)})
    semaphore = asyncio.Semaphore(ASSESSMENT_CONCURRENCY)

    async def grade(case_key: str, repeat: int, condition: str) -> int:
        async with semaphore:
            freeze_evaluation(args)
            case = cases[case_key]
            selected = [
                (path, row)
                for path, attempt, row in rows
                if attempt["case"] == case_key and attempt["repeat"] == repeat
            ]
            available = [
                (path, row)
                for path, row in selected
                if row and not row["error"] and (path / f"{condition}-speech.wav").exists()
            ]
            random.Random(f"{manifest['version']}:{case_key}:{repeat}:{condition}").shuffle(available)
            samples = [
                (f"sample-{i + 1}", (path / f"{condition}-speech.wav").read_bytes())
                for i, (path, _) in enumerate(available)
            ]
            report = {
                "case": case_key,
                "repeat": repeat,
                "condition": condition,
                "planned": len(selected),
                "available": len(samples),
                "mapping": {sample_id: path.name for (sample_id, _), (path, _) in zip(samples, available, strict=True)},
                "error": "Assessment interrupted before verdict",
            }
            failures = len(selected) - len(samples)
            try:
                assessment, raw, protocol = await judge_audio(case.context, case.delivery, samples)
                report.update(assessment=assessment.model_dump(), provider=raw, protocol=protocol)
                report.pop("error")
                report["script_distances"] = {
                    item.sample_id: word_distance(case.reply, item.transcript) for item in assessment.samples
                }
                failures += sum(not item.assessable for item in assessment.samples)
            except Exception as exc:
                report.update(judge_failure(exc))
                failures += 1
            finally:
                write_json(destination / f"{case_key}-{repeat}-{condition}.json", report)
            print(f"assess {case_key}/{repeat}/{condition}: {report.get('error', 'retained')}", flush=True)
            return failures

    failures = await asyncio.gather(*(grade(*job) for job in jobs))
    freeze_evaluation(args)
    return int(any(failures))


async def controls(args: argparse.Namespace) -> int:
    root = freeze_evaluation(args) / "controls"
    root.mkdir(exist_ok=False)
    originals = sorted(args.output.glob("*-brief_price-realtime-*/clean.wav"))
    if not originals:
        raise ValueError("Collect brief_price with a realtime voice before judge controls")
    with wave.open(str(originals[0]), "rb") as wav:
        pcm = wav.readframes(wav.getnframes())
    flattened = flatten_pitch(pcm)
    variants = {
        "original": pcm,
        "duplicate": pcm,
        "flat_pitch": flattened,
        "silence": bytes(len(pcm)),
        "reversed": np.frombuffer(pcm, dtype="<i2")[::-1].tobytes(),
    }
    case = next(case for case in CASES if case.key == "brief_price")
    failures = 0
    for order in range(2):
        named = list(variants.items())
        if order:
            named.reverse()
        samples = [(f"sample-{i + 1}", wav_bytes(audio, RATE)) for i, (_, audio) in enumerate(named)]
        report = {"mapping": {sample_id: name for (sample_id, _), (name, _) in zip(samples, named, strict=True)}}
        report["acoustics"] = {name: acoustics(audio, RATE) for name, audio in named}
        try:
            result, raw, protocol = await judge_audio(case.context, case.delivery, samples)
            report.update(assessment=result.model_dump(), provider=raw, protocol=protocol)
            report["checks"] = control_checks(result, report["mapping"])
            failures += sum(not passed for passed in report["checks"].values())
        except Exception as exc:
            report.update(judge_failure(exc))
            failures += 1
        write_json(root / f"order-{order}.json", report)
    for name, audio in variants.items():
        (root / f"{name}.wav").write_bytes(wav_bytes(audio, RATE))
    wrong_context = next(case for case in CASES if case.key == "sensitive_cancel")
    report = {"context": wrong_context.context, "source": originals[0].name}
    try:
        result, raw, protocol = await judge_audio(
            wrong_context.context, wrong_context.delivery, [("sample-1", wav_bytes(pcm, RATE))]
        )
        report.update(assessment=result.model_dump(), provider=raw, protocol=protocol)
        score = result.samples[0].appropriateness
        report["checks"] = {"wrong_context_rejected": score is not None and score <= 2}
        failures += sum(not passed for passed in report["checks"].values())
    except Exception as exc:
        report.update(judge_failure(exc))
        failures += 1
    write_json(root / "wrong-context.json", report)
    return int(bool(failures))


def control_checks(result, mapping: dict[str, str]) -> dict[str, bool]:
    rows = {mapping[item.sample_id]: item for item in result.samples}
    original, duplicate, flat, silence, reversed_ = (
        rows[name] for name in ("original", "duplicate", "flat_pitch", "silence", "reversed")
    )
    fields = AUDIO_RATING_FIELDS
    return {
        "duplicate_stable": original.transcript == duplicate.transcript
        and all(getattr(original, field) == getattr(duplicate, field) for field in fields),
        "silence_unassessable": not silence.assessable
        and not silence.transcript
        and all(getattr(silence, field) is None for field in fields),
        "reversed_unintelligible": reversed_.intelligibility is not None and reversed_.intelligibility <= 2,
        "flattening_detected": original.expressiveness is not None
        and flat.expressiveness is not None
        and original.expressiveness > flat.expressiveness,
    }


def percentiles(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": float(np.percentile(values, 50)) if values else None,
        "p90": float(np.percentile(values, 90)) if values else None,
    }


def duplicate_rating_checks(verdicts: list[dict]) -> dict:
    groups = {}
    for item in verdicts:
        key = (item["case"], item["condition"], item["pcm_sha256"])
        groups.setdefault(key, []).append(item)
    duplicates = [items for items in groups.values() if len(items) > 1]
    disagreements = []
    for items in duplicates:
        differing = {
            field: [item[field] for item in items]
            for field in AUDIO_RATING_FIELDS
            if len({item[field] for item in items}) > 1
        }
        if differing:
            disagreements.append(
                {
                    "case": items[0]["case"],
                    "condition": items[0]["condition"],
                    "pcm_sha256": items[0]["pcm_sha256"],
                    "ratings": differing,
                    "attempts": [item["attempt"] for item in items],
                }
            )
    return {
        "groups": len(duplicates),
        "consistent": len(duplicates) - len(disagreements),
        "disagreements": disagreements,
        "passed": bool(duplicates) and not disagreements,
    }


async def summarize(args: argparse.Namespace) -> int:
    manifest = json.loads((args.output / "manifest.json").read_text())
    rows = retained_attempts(args.output, manifest)
    root = evaluation_root(args)
    root.mkdir(parents=True, exist_ok=True)
    plan = json.loads((root / "plan.json").read_text()) if (root / "plan.json").exists() else None
    if plan:
        rows = [(path, attempt, result) for path, attempt, result in rows if attempt["case"] in plan["cases"]]
    verdicts = {}
    assessment_errors = []
    for path in sorted((root / "assessment").glob("*.json")):
        report = json.loads(path.read_text())
        if report.get("error"):
            assessment_errors.append({"file": path.name, "error": report["error"]})
        for item in report.get("assessment", {}).get("samples", []):
            name = report["mapping"][item["sample_id"]]
            segment = next(part for part in report["protocol"]["segments"] if part["sample_id"] == item["sample_id"])
            verdicts[name, report["condition"]] = {
                **item,
                "script_distance": report["script_distances"][item["sample_id"]],
                "case": report["case"],
                "condition": report["condition"],
                "attempt": name,
                "pcm_sha256": segment["pcm_sha256"],
            }
    groups = {}
    for path, attempt, result in rows:
        arm = "/".join(attempt[key] for key in ("lane", "voice", "role"))
        group = groups.setdefault(arm, {"planned": 0, "captured": 0, "errors": [], "latency_s": [], "conditions": {}})
        group["planned"] += 1
        if result is None or result["error"]:
            group["errors"].append({"attempt": path.name, "error": result["error"] if result else "unstarted"})
            continue
        group["captured"] += 1
        latency = (
            result["buffer_ready_s"] - result["request_s"]
            if attempt["lane"] == VoiceLane.SPEECHKIT
            else result["first_non_silent_packet_s"] - result["input_end_s"]
        )
        group["latency_s"].append(latency)
        prepared = json.loads((path / "prepared.json").read_text()) if (path / "prepared.json").exists() else {}
        for condition in ("clean", "phone"):
            entries = group["conditions"].setdefault(condition, [])
            entries.append(
                {
                    "attempt": path.name,
                    "case": attempt["case"],
                    "repeat": attempt["repeat"],
                    "judgment": verdicts.get((path.name, condition)),
                    "acoustics": prepared.get("acoustics", {}).get(condition),
                }
            )
    for arm, group in groups.items():
        group["latency_s"] = {
            "boundary": "buffered utterance ready after text request"
            if arm.startswith("speechkit/")
            else "first audible packet received after spoken cue ended; not device playback",
            **percentiles(group["latency_s"]),
        }
        for condition, entries in group["conditions"].items():
            judgments = [entry["judgment"] for entry in entries if entry["judgment"]]
            group["conditions"][condition] = {
                "judged": len(judgments),
                "assessable": sum(item["assessable"] for item in judgments),
                "rating_counts": {
                    field: dict(Counter(str(item[field]) for item in judgments)) for field in AUDIO_RATING_FIELDS
                },
                "script_distance": percentiles([item["script_distance"] for item in judgments]),
                "f0_span_semitones": percentiles(
                    [
                        entry["acoustics"]["f0_span_semitones"]
                        for entry in entries
                        if entry["acoustics"] and entry["acoustics"]["f0_span_semitones"] is not None
                    ]
                ),
                "entries": entries,
            }
    control_reports = {path.name: json.loads(path.read_text()) for path in sorted((root / "controls").glob("*.json"))}
    summary = {
        "version": manifest["version"],
        "capture_sources": manifest["sources"],
        "evaluation": json.loads((root / "source.json").read_text()) if (root / "source.json").exists() else None,
        "planned": len(rows),
        "captured": sum(group["captured"] for group in groups.values()),
        "assessments_expected": len(rows) * 2,
        "assessments_received": len(verdicts),
        "assessment_errors": assessment_errors,
        "duplicate_rating_checks": duplicate_rating_checks(list(verdicts.values())),
        "controls": {
            name: {"checks": report.get("checks"), "error": report.get("error")}
            for name, report in control_reports.items()
        },
        "metered_live_usd": sum(
            result["cost_usd"] for _, _, result in rows if result and result["cost_usd"] is not None
        ),
        "cost_limit": "Live metered subtotal only; Yandex, trigger and judge costs excluded, not zero",
        "arms": groups,
    }
    write_json(root / "summary.json", summary)
    return int(
        summary["captured"] != summary["planned"]
        or len(verdicts) != len(rows) * 2
        or bool(assessment_errors)
        or not summary["duplicate_rating_checks"]["passed"]
        or len(control_reports) != 3
        or any(report.get("error") or not all(report.get("checks", {}).values()) for report in control_reports.values())
        or any(not item["assessable"] for item in verdicts.values())
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Voice/style compatibility and local automated contextual-reading comparison"
    )
    parser.add_argument("--suite", choices=["catalog", "prosody"], default="catalog")
    parser.add_argument("--phase", choices=["collect", "prepare", "assess", "controls", "summarize"], default="collect")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--live-reference",
        action="store_true",
        help="Include the GPT-Live reference in prosody collection",
    )
    parser.add_argument("--voices", nargs="+")
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--label", default=AUDIO_JUDGE_VERSION)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 5:
        parser.error("--repeats must be between 1 and 5")
    if args.live_reference and (args.suite != "prosody" or args.phase != "collect"):
        parser.error("--live-reference requires --suite prosody --phase collect")
    if args.suite == "prosody" and args.voices:
        parser.error("Prosody uses the declared matched settings, not --voices")
    phase = {"collect": collect, "prepare": prepare, "assess": assess, "controls": controls, "summarize": summarize}[
        args.phase
    ]
    sys.exit(asyncio.run(phase(args)))


if __name__ == "__main__":
    main()
