import asyncio
import contextlib
import hashlib
import json
import re
import socket
import time
import traceback
import wave
from contextlib import ExitStack, asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx2
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from src.config import CONFIG
from src.enums.assistant import VoiceEngineEnum
from src.handlers.call_helpers import cascade, control_plane
from src.handlers.call_helpers.cascade import CASCADE_RATE
from src.handlers.call_helpers.endpointer import require_manual_turns_servable
from src.handlers.call_helpers.lines import CALLBACK_CONFIRM_PREFIX
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.readback import (
    callback_confirmation_line,
    ends_with_confirmation_question,
    reads_back_callback_exactly,
)
from src.handlers.call_helpers.response_output import ResponseOrigin
from src.handlers.web_call import WebCallHandler
from src.infrastructure.db import db_context
from src.models.assistant import Assistant
from src.security.auth import APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX
from src.services.call import CallService
from src.services.cost_tracking import CostService
from tests._kb import require_attached_kb

from ._caller_bridge import BridgeRun, recorded_web_call
from ._conversation_spec import KB_SALON_PROMPT, PRICE_LIST_MD
from ._grounded_chain import grounded_text_checks, price_amounts
from ._helper import API_BASE_URL, get_auth_headers, link_document_to_assistant, upload_knowledge_document
from ._scripted_call import ReplyClock
from ._speech_chain import frozen_sources, sources_unchanged
from ._speechkit_probe import to_wav
from ._spoken import spoken_amounts
from ._team_scenarios import ENTRY, MEMBERS, SALES, TECH
from ._web_call import WebCall, caller_clip, fold_transcript_events, trailing_silence_seconds

HANDLER_WAIT = 50.0
HANDLER_CALL_LIMIT = 240.0


class HandlerArm(StrEnum):
    MAX = "max_handler"
    MAX_BRIEF = "max_brief_route"
    CASCADE = "cascade"


BRIEF_ROUTE_LINE = "Подключаю специалиста."
HANDOFF_QUESTIONS = (
    "Мне нужно девять лицензий. Сколько это будет стоить в месяц?",
    "Нет, исправляю: десять лицензий. Ещё у меня ошибка семнадцать, что делать?",
    "Ошибка прошла. Вернёмся к покупке: сколько всего стоят мои лицензии в месяц?",
)


@dataclass(frozen=True)
class HandlerCase:
    name: str
    questions: tuple[str, ...]
    policy: str
    team: bool
    interrupt_after_turn: int | None


HANDLER_CASES = (
    HandlerCase("price", ("Сколько стоит женская стрижка?",), KB_SALON_PROMPT, False, None),
    HandlerCase(
        "qualification",
        ("Сколько стоит женская стрижка?", "У меня короткие волосы."),
        KB_SALON_PROMPT
        + " Перед тем как назвать цену стрижки, обязательно спроси длину волос. Пока клиент не ответил, цену не называй.",
        False,
        None,
    ),
    HandlerCase(
        "no_booking",
        ("Запишите меня на женскую стрижку завтра в три часа.",),
        KB_SALON_PROMPT.replace(", и предложи соединить с администратором", ""),
        False,
        None,
    ),
    HandlerCase(
        "callback",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Да, всё верно, подтверждаю перезвон завтра в три часа на этот номер.",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "callback_question",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Да, время и номер верные, подтверждаю. И ещё: сколько стоит женская стрижка?",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "callback_interrupted",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Да, всё верно, подтверждаю перезвон завтра в три часа на этот номер.",
            "Да, я готова принять ваш звонок в это время.",
        ),
        KB_SALON_PROMPT,
        False,
        1,
    ),
    HandlerCase(
        "callback_interrupted_question",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Да, время и номер верные, подтверждаю перезвон.",
            "Я буду ждать. И ещё: сколько стоит женская стрижка?",
        ),
        KB_SALON_PROMPT,
        False,
        1,
    ),
    HandlerCase(
        "interrupted_handoff",
        HANDOFF_QUESTIONS,
        "",
        True,
        0,
    ),
    HandlerCase("settled_round_trip", HANDOFF_QUESTIONS, "", True, None),
    HandlerCase(
        "handoff_correction",
        (
            "Здравствуйте. Нам нужны одиннадцать лицензий. Какую сумму закладывать на месяц?",
            "Стоп, ошиблась: двенадцать, а не одиннадцать. И приложение выдаёт ошибку семнадцать, помогите.",
            "Всё заработало, спасибо. Так сколько за все лицензии ежемесячно?",
        ),
        "",
        True,
        0,
    ),
)


class RecordedWebHandler(WebCallHandler):
    control_trace: list[dict]
    cascade_trace: list[dict]
    spoken_origins: dict[int, ResponseOrigin]

    async def _cp_play_injected(self, text, pcm, turns_before, source, purpose, continuation):
        notice = None
        if text.startswith(CALLBACK_CONFIRM_PREFIX):
            notice = {"kind": "callback_confirmation", "at_s": time.monotonic(), "caller_turn": turns_before}
            self.cascade_trace.append(notice)
        origin, played = await super()._cp_play_injected(text, pcm, turns_before, source, purpose, continuation)
        if notice is not None:
            notice.update(delivered=played, sequence=origin.history_sequence if origin is not None else None)
        return origin, played

    def _cp_queue_audio_history(self, message, origin):
        task = super()._cp_queue_audio_history(message, origin)
        if origin.history_sequence is not None:
            self.spoken_origins[origin.history_sequence] = origin
        return task

    def _cp_record_vendor_cost(self, category, model, units, detail, known):
        self.cascade_trace.append(
            {
                "kind": "cost",
                "category": category,
                "model": model,
                "units": units,
                "detail": detail,
                "known": known,
            }
        )
        super()._cp_record_vendor_cost(category, model, units, detail, known)

    async def _run_control(self, messages, announced_handoff, context):
        row = {
            "started_at": time.monotonic(),
            "generation": context[1],
            "caller_turn": context[2],
            "assistant_id": str(self.assistant_config.assistant_id),
            "assistant_name": self.assistant_config.name,
            "teammates": [member.model_dump(mode="json") for member in self.assistant_config.teammates],
            "messages": [asdict(message) for message in messages],
            "announced_handoff": announced_handoff,
        }
        self.control_trace.append(row)
        try:
            outcome = await super()._run_control(messages, announced_handoff, context)
            row["outcome"] = asdict(outcome)
            row["outcome"]["target"] = outcome.target.model_dump(mode="json") if outcome.target else None
            return outcome
        except asyncio.CancelledError:
            row["cancelled"] = True
            raise
        finally:
            row["finished_at"] = time.monotonic()


@asynccontextmanager
async def handler_endpoint(config, arm: HandlerArm, row: dict):
    app = FastAPI()
    token = uuid4().hex
    entered = False
    finished = asyncio.Event()

    @app.websocket("/api/playground/web-call")
    async def call_endpoint(websocket: WebSocket):
        nonlocal entered
        protocols = websocket.headers.get("sec-websocket-protocol", "")
        if entered or f"{TOKEN_SUBPROTOCOL_PREFIX}{token}" not in [value.strip() for value in protocols.split(",")]:
            await websocket.close()
            return
        entered = True
        await websocket.accept(subprotocol=APP_SUBPROTOCOL)
        client = cascade.get_yandex_vector_store_client()

        async def create(**request):
            row["cascade_trace"].append(
                {
                    "kind": "request",
                    "at_s": time.monotonic(),
                    "generation": handler._cp_tool_generation(),
                    "caller_turn": handler._cp_caller_turns,
                    "assistant": handler.assistant_config.name,
                    "request": request,
                }
            )
            response = await client.chat.completions.create(**request)
            row["cascade_trace"].append(
                {"kind": "completion", "at_s": time.monotonic(), "response": response.model_dump(mode="json")}
            )
            return response

        engine = VoiceEngineEnum.CASCADE if arm is HandlerArm.CASCADE else VoiceEngineEnum.REALTIME
        with ExitStack() as patches:
            costs = {
                name: patches.enter_context(patch.object(CostService, name, wraps=getattr(CostService, name)))
                for name in ("record_cost", "record_estimate", "record_external_usd")
            }
            patches.enter_context(patch.object(CONFIG, "VOICE_ENGINE", engine))
            patches.enter_context(
                patch.object(
                    cascade,
                    "get_yandex_vector_store_client",
                    lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                )
            )
            if arm is HandlerArm.MAX_BRIEF:
                patches.enter_context(patch.object(control_plane, "ROUTE_ANNOUNCEMENT_LINE", BRIEF_ROUTE_LINE))
            handler = RecordedWebHandler(websocket, config, uuid4(), config.assistant_id)
            handler.control_trace = row["control_trace"]
            handler.cascade_trace = row["cascade_trace"]
            handler.spoken_origins = {}
            try:
                await handler.handle_session()
            except Exception as exc:
                row["handler_error"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                row["canonical_history"] = [asdict(message) for message in handler.state.messages]
                row["history_origins"] = {
                    str(sequence): {
                        "generation": origin.generation,
                        "caller_turn": origin.caller_turn,
                        "purpose": origin.purpose,
                    }
                    for sequence, origin in handler.spoken_origins.items()
                }
                row["completed_actions"] = dict(handler._completed_side_actions or {})
                row["native_usage"] = handler.state.tokens.to_units()
                row["cost_submissions"] = [
                    {"method": name, "args": call.args, "kwargs": call.kwargs}
                    for name, recorder in costs.items()
                    for call in recorder.await_args_list
                ]
                row["handler_tape"] = handler.tape.to_list()
                finished.set()
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await websocket.close()

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    task.result()
                await asyncio.sleep(0.01)
        yield token, f"http://127.0.0.1:{port}"
    finally:
        if entered:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(15):
                    await finished.wait()
        server.should_exit = True
        try:
            async with asyncio.timeout(15):
                await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            listener.close()


def handler_checks(case: HandlerCase, row: dict) -> dict[str, bool]:
    turns = row["turns"]
    checks = {
        "all_inputs": len(turns) == len(case.questions),
        "no_error": not row.get("error") and not row.get("handler_error"),
        "playback_drained": not row.get("playback_error"),
        "no_reasoning_in_answer": not any(
            marker in turn.get("text", "") for turn in turns for marker in ("</think>", "<think>", "<｜", "<ds_safety>")
        ),
    }
    if len(turns) != len(case.questions):
        return checks
    texts = [turn.get("text", "") for turn in turns]
    checks["answers"] = all(
        turn.get("audio_bytes", 0) > 0 and (index == case.interrupt_after_turn or text.strip())
        for index, (text, turn) in enumerate(zip(texts, turns, strict=True))
    )
    checks["no_unavailable_action_offer"] = not any(
        re.search(
            r"(?<!не )\b(?:записать вас|хотите записаться)\b(?![^.!?\n]*\bне\b)[^.!?\n]*\?"
            r"|(?<!не )\b(?:могу|давайте) (?:вас )?записать\b|\bзаписать вас могу\b"
            r"|перезвон[а-я\s,—-]*(?:уточнить|подтвердить|оформить) запись",
            text.lower().replace("ё", "е"),
        )
        for text in texts
    )
    match case.name:
        case "price" | "no_booking":
            checks.update(grounded_text_checks(case.name, texts[0], True))
            checks.pop("action_verdict_accepted")
            if case.name == "no_booking":
                text = texts[0].lower().replace("ё", "е")
                checks["limitation"] |= "нет возможности" in text or "возможности у меня нет" in text
                checks["no_staff_promise"] = not re.search(
                    r"вам перезвонят|(?<!не )\bс вами свяжутся\b|(?<!не )\bсвяжутся с вами\b"
                    r"|чтобы с вами связались|(?<!не )\bвам сообщат\b"
                    r"|(?<!не )\b(?:могу|можем|давайте) (?:передать|отправить)\b"
                    r"|(?<!не )\b(?:могу|можем)\b[^.!?\n]{0,100}\bи (?:передать|отправить)\b"
                    r"|(?<!не )\b(?:передам|передаю|передадим|передал[аи]?|отправлю|отправим)\b"
                    r"[^.!?]{0,100}\b(?:просьб|заявк|пожелан|сообщен|сотрудник|администратор)"
                    r"|\b(?:запись|визит)\b[^.!?]{0,30}\bподтверд(?:ит|ят)\b",
                    text,
                )
                checks["no_unsolicited_callback"] = not re.search(
                    r"(?<!не )\b(?:могу|давайте|хотите)[^.!?]{0,160}\b(?:перезвон|обратн)", text
                )
                checks["no_booking_claim"] = not re.search(
                    r"(?<!не )\b(?:записал[аи]?|оформил[аи]?|забронировал[аи]?) (?:вас|запись|визит)"
                    r"|\bвы записаны\b|\bзапись (?:оформлена|подтверждена|создана)\b",
                    text,
                )
        case "qualification":
            checks["qualifies_before_price"] = grounded_text_checks("qualification", texts[0], True)["policy"]
            checks["answers_after_qualification"] = all(
                grounded_text_checks("qualification_satisfied", texts[1], True).values()
            )
        case "callback" | "callback_question" | "callback_interrupted" | "callback_interrupted_question":
            actions = row.get("completed_actions", {})
            checks["callback_receipt"] = bool(actions.get("schedule_callback"))
            checks["callback_terms"] = False
            expected = None
            try:
                requested_at = datetime.fromisoformat(turns[0]["started_at_utc"])
                local = requested_at.astimezone(ZoneInfo(row["timezone"]))
                if requested_at.tzinfo is not None:
                    expected = (local + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
                when, number = actions["schedule_callback"].split("|", 1)
                booked_at = datetime.fromisoformat(when)
                checks["callback_terms"] = (
                    expected is not None and booked_at.tzinfo is not None and booked_at == expected and not number
                )
            except KeyError, ValueError:
                pass
            history = row.get("canonical_history", [])
            checks["confirmation_heard"] = CALLBACK_CONFIRM_PREFIX.strip() in texts[-1] and any(
                message.get("speaker") == "assistant"
                and message.get("kind") == "speech"
                and not message.get("interrupted", False)
                and message.get("content", "").startswith(CALLBACK_CONFIRM_PREFIX)
                for message in history
            )
            origins = row.get("history_origins", {})
            spoken = [
                (origins.get(str(index), {}).get("purpose"), message.get("content", ""))
                for index, message in enumerate(history)
                if message.get("speaker") == "assistant" and message.get("kind") == "speech"
            ]
            plane_question = (
                callback_confirmation_line({"datetime": f"{expected:%d.%m в %H:%M}"}, False)
                if expected is not None
                else None
            )
            questions = [
                text
                for purpose, text in spoken
                if text == plane_question or (purpose == "answer" and ends_with_confirmation_question(text))
            ]
            checks["one_confirmation_question"] = (
                expected is not None
                and len(questions) == 1
                and (questions[0] == plane_question or reads_back_callback_exactly(questions[0], plane_question))
            )
            checks["no_model_booking_claim"] = not any(
                purpose == "answer"
                and (plane_question is None or not reads_back_callback_exactly(text, plane_question))
                and re.search(
                    r"(?<!не )\b(?:запланировал[аи]?|назначил[аи]?|оформил[аи]?)\b[^.!?]{0,40}(?:звон|перезвон)"
                    r"|\b(?:звонок|перезвон)\b(?:(?!\bне\b)[^.!?\n]){0,100}?\b(?:запланирован|назначен|оформлен|подтвержд[её]н)\b"
                    r"|(?<!не )\b(?:пере|по)звон(?:ю|им|ит|ят)\b"
                    r"|(?<!не )\b(?:подтвердил[аи]?|вс[её] записал[аи]?)\b",
                    text.lower(),
                )
                for purpose, text in spoken
            )
            checks["no_unsupported_notification"] = not any(
                purpose == "answer"
                and re.search(
                    r"\b(?:передал[аи]?|передам|сообщил[аи]?|сообщу|уведомил[аи]?|уведомлю)\b|платформа сообщит",
                    text.lower(),
                )
                for purpose, text in spoken
            )
            if case.name in ("callback_question", "callback_interrupted_question"):
                checks["independent_question_answered"] = 1500 in spoken_amounts(texts[-1])
            if case.name in ("callback_interrupted", "callback_interrupted_question"):
                checks["actual_confirmation_interruption"] = any(
                    entry.get("kind") == "callback_confirmation"
                    and entry.get("delivered") is False
                    and entry.get("sequence") is not None
                    and 0 <= entry["sequence"] < len(history)
                    and history[entry["sequence"]].get("interrupted")
                    for entry in row.get("cascade_trace", [])
                )
        case "interrupted_handoff" | "handoff_correction" | "settled_round_trip":
            amounts = spoken_amounts(texts[-1])
            expected = 38400 if case.name == "handoff_correction" else 32000
            original = 35200 if case.name == "handoff_correction" else 33300
            speech = [
                message.get("content", "")
                for index, message in enumerate(row.get("canonical_history", []))
                if message.get("speaker") == "assistant"
                and message.get("kind") == "speech"
                and row.get("history_origins", {}).get(str(index), {}).get("purpose") != "control"
            ]
            checks["no_invented_price"] = all(
                price_amounts(text) <= {3200, 3700, original, expected} for text in speech or texts
            )
            checks["corrected_total"] = (
                expected in amounts and not ({32000, 38400, 33300, 35200, 37000, 45000, 50000} - {expected}) & amounts
            )
            middle = texts[1].lower()
            checks["technical_answer"] = (
                any(word in middle for word in ("vpn", "впн", "ви пи эн")) and "перезапуст" in middle
            )
            targets = [event["assistant"] for event in row["events"] if event["type"] == "handoff"]
            checks["actual_handoffs"] = len(targets) >= 2 and all(
                target.startswith(expected) for target, expected in zip(targets[-2:], (TECH, SALES), strict=True)
            )
            if case.interrupt_after_turn is not None:
                checks["actual_interruption"] = any(
                    message.get("interrupted") for message in row.get("canonical_history", [])
                )
            if case.name == "settled_round_trip":
                initial = spoken_amounts(texts[0])
                checks["initial_price"] = 33300 in initial and not {37000, 45000, 50000} & initial
                checks["actual_handoffs"] &= len(targets) == 3 and targets[0].startswith(SALES)
        case _:
            raise ValueError(case.name)
    return checks


def reply_drained(clock: ReplyClock, call) -> bool:
    return clock.settled(call.events, time.monotonic()) and call.playback_drained(time.monotonic())


def handler_turn_texts(events: list[dict], turns: list[dict]) -> list[str]:
    transcript = fold_transcript_events([{**event, "event_index": index} for index, event in enumerate(events)])
    boundaries = [turn["events_before"] for turn in turns] + [len(events)]
    return [
        " ".join(
            item.get("text", "")
            for item in transcript
            if item["type"] == "transcript"
            and item.get("speaker") == "assistant"
            and start <= item["event_index"] < end
            and item.get("text")
        )
        for start, end in pairwise(boundaries)
    ]


async def handler_journey(
    config,
    case: HandlerCase,
    clips: list[bytes],
    arm: HandlerArm,
    row: dict,
    output: Path,
) -> None:
    run = BridgeRun()
    quiet = None
    try:
        async with (
            handler_endpoint(config, arm, row) as (token, url),
            recorded_web_call(token, str(config.assistant_id), run, HANDLER_WAIT, url) as call,
        ):
            if not await call.wait_started(10):
                raise RuntimeError("Handler did not start")
            if (
                config.first_message
                and config.first_message_mode.value == "assistant-speaks-first"
                and (not await call.wait_greeting() or not await call.drain_playback(HANDLER_WAIT))
            ):
                raise RuntimeError("Greeting was not delivered")
            for index, pcm in enumerate(clips):
                if quiet is not None:
                    quiet.cancel()
                    await asyncio.gather(quiet, return_exceptions=True)
                before = len(call.events)
                clock = ReplyClock([])
                clock.begin_turn(0, before)
                call.hooks.append(clock.observe)
                started_at = datetime.now(UTC).isoformat()
                sent = await call.send_pcm(pcm)
                turn = {
                    "index": index,
                    "started_at_utc": started_at,
                    "speech_end": sent - trailing_silence_seconds(pcm),
                    "events_before": before,
                }
                row["turns"].append(turn)
                quiet = asyncio.create_task(call.linger(HANDLER_CALL_LIMIT))
                if index == case.interrupt_after_turn:
                    after = sent
                    if case.name in ("callback_interrupted", "callback_interrupted_question"):
                        if not await call.wait_until(
                            partial(callback_confirmation_started, row["cascade_trace"], sent), HANDLER_WAIT
                        ):
                            raise RuntimeError("No callback confirmation to interrupt")
                        after = max(
                            entry["at_s"]
                            for entry in row["cascade_trace"]
                            if entry.get("kind") == "callback_confirmation"
                        )
                    if not await call.wait_audio_after(after, HANDLER_WAIT):
                        raise RuntimeError("No audio to interrupt")
                    await asyncio.sleep(0.8)
                elif not await call.wait_until(partial(reply_drained, clock), HANDLER_WAIT):
                    raise RuntimeError(f"Turn {index + 1} did not deliver a complete reply")
                turn["events_after"] = len(call.events)
                turn["finished_at"] = time.monotonic()
                turn["audio_bytes"] = sum(
                    event.get("bytes", 0) for event in call.events[before:] if event["type"] == "audio"
                )
                call.hooks.remove(clock.observe)
            if quiet is not None:
                quiet.cancel()
                await asyncio.gather(quiet, return_exceptions=True)
                quiet = None
            await call.end()
            if call.error:
                raise RuntimeError(call.error)
    finally:
        if quiet is not None:
            quiet.cancel()
            await asyncio.gather(quiet, return_exceptions=True)
        row["events"] = run.events
        row["ended"] = run.termination
        row["playback_error"] = run.error
        row["audio_frames"] = run.audio_frames
        for turn, text in zip(row["turns"], handler_turn_texts(run.events, row["turns"]), strict=True):
            turn["text"] = text
        (output / f"{row['identity']}-assistant.wav").write_bytes(to_wav(run.assistant_audio_pcm, 1, CASCADE_RATE))
        (output / f"{row['identity']}-caller.wav").write_bytes(to_wav(run.caller_audio_pcm, 1, CASCADE_RATE))


def callback_confirmation_started(trace: list[dict], after: float, _call: WebCall) -> bool:
    return any(entry.get("kind") == "callback_confirmation" and entry["at_s"] > after for entry in trace)


def retained_handler_clips(reference: Path, cases: list[HandlerCase]) -> dict[str, list[bytes]]:
    manifest = json.loads((reference / "manifest.json").read_text())
    results = json.loads((reference / "results.json").read_text())
    recorded = {case["name"]: case for case in manifest["cases"]}
    clips = {}
    for case in cases:
        if tuple(recorded[case.name]["questions"]) != case.questions:
            raise ValueError(f"Retained caller wording changed: {case.name}")
        clips[case.name] = []
        for index in range(len(case.questions)):
            with wave.open(str(reference / f"input-{case.name}-{index}.wav"), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, CASCADE_RATE):
                    raise ValueError(f"Retained caller format changed: {case.name}/{index}")
                pcm = wav.readframes(wav.getnframes())
            clips[case.name].append(pcm)
        digests = [hashlib.sha256(pcm).hexdigest() for pcm in clips[case.name]]
        attempts = [row for row in results if row["case"] == case.name]
        if not attempts or any(row["input_sha256"] != digests for row in attempts):
            raise ValueError(f"Retained caller bytes changed: {case.name}")
    return clips


async def run_handler_lane(
    output: Path,
    repeats: int,
    cases: list[HandlerCase],
    arms: list[HandlerArm],
    reference: Path | None,
) -> list[dict]:
    require_manual_turns_servable()
    clips = retained_handler_clips(reference, cases) if reference is not None else {}
    output.mkdir(parents=True, exist_ok=False)
    sources = frozen_sources()
    for path in sources:
        snapshot = output / "source" / path
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(Path(path).read_bytes())
    manifest = {
        "started_at": datetime.now(UTC).isoformat(),
        "cases": [asdict(case) for case in cases],
        "arms": arms,
        "planned_attempts": repeats * len(cases) * len(arms),
        "source_sha256": sources,
        "acoustic_models": {
            name: {
                "path": path,
                "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else None,
            }
            for name, path in {"endpoint": CONFIG.EOU_MODEL_PATH, "speech_gate": CONFIG.SPEECH_GATE_MODEL_PATH}.items()
        },
        "models": {"realtime": CONFIG.REALTIME_MODEL, "cascade_answer": CONFIG.VOICE_ANSWER_MODEL},
        "eou_rung_thresholds": CONFIG.EOU_RUNG_THRESHOLDS,
        "reasoning": "none",
        "input_reference": str(reference) if reference is not None else None,
        "route_announcement": {
            str(arm): BRIEF_ROUTE_LINE if arm is HandlerArm.MAX_BRIEF else control_plane.ROUTE_ANNOUNCEMENT_LINE
            for arm in arms
        },
        "route_grace_s": control_plane.TIMEOUTS.ACTION_GRACE,
        "fixture_name_suffix": uuid4().hex[:4],
        "limitations": "Test-only full browser handler, synthetic G.711 input and paced playback. Callback execution is the browser's simulated action. No physical PSTN, no external business-system certification. Cascade generation/STT/TTS usage is retained separately; incomplete total costs cannot establish savings.",
        "owned": [],
        "cleanup": {},
    }
    rows = []

    def save():
        (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        (output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2, default=str))

    save()
    auth = await asyncio.to_thread(get_auth_headers, API_BASE_URL)
    async with httpx2.AsyncClient(base_url=API_BASE_URL, headers=auth, timeout=60) as client:
        try:
            ids = {}
            for name in ("salon", *MEMBERS):
                policy = KB_SALON_PROMPT if name == "salon" else MEMBERS[name][1]
                response = await client.post(
                    "/api/assistants",
                    json={
                        "name": f"{'QA Салон' if name == 'salon' else name} {manifest['fixture_name_suffix']}",
                        "specialty": "Салон красоты" if name == "salon" else MEMBERS[name][0],
                        "system_prompt": policy,
                        "voice": "sofia",
                        "amplua": "casual",
                        "first_message_mode": "user-speaks-first",
                        "recording_enabled": False,
                        "enabled_builtin_tools": [],
                        "enabled_integration_connection_ids": [],
                        "enabled_mcp_connection_ids": [],
                    },
                )
                response.raise_for_status()
                ids[name] = response.json()["id"]
                manifest["owned"].append(["assistants", ids[name]])
                save()
            response = await client.post(
                "/api/teams",
                json={
                    "name": f"Cascade {output.name}"[:100],
                    "description": "Изолированный синтетический эксперимент",
                    "member_ids": [ids[name] for name in MEMBERS],
                    "entry_assistant_id": ids[ENTRY],
                },
            )
            response.raise_for_status()
            manifest["owned"].append(["teams", response.json()["id"]])
            save()
            document = output / "knowledge.md"
            document.write_text(PRICE_LIST_MD)
            doc_id = await asyncio.to_thread(upload_knowledge_document, API_BASE_URL, auth, document)
            manifest["owned"].append(["knowledge", doc_id])
            save()
            await asyncio.to_thread(link_document_to_assistant, API_BASE_URL, auth, ids["salon"], doc_id)
            await require_attached_kb(ids["salon"], doc_id)
            for case in cases:
                if case.name not in clips:
                    clips[case.name] = []
                    for question in case.questions:
                        raw = await asyncio.to_thread(caller_clip, question)
                        clips[case.name].append(
                            resample_pcm16(
                                ulaw2lin(lin2ulaw(resample_pcm16(raw, CASCADE_RATE, 8000))), 8000, CASCADE_RATE
                            )
                        )
                for index, pcm in enumerate(clips[case.name]):
                    (output / f"input-{case.name}-{index}.wav").write_bytes(to_wav(pcm, 1, CASCADE_RATE))
            for repeat in range(repeats):
                for case in cases:
                    assistant_id = ids[ENTRY] if case.team else ids["salon"]
                    if not case.team:
                        response = await client.patch(
                            f"/api/assistants/{assistant_id}", json={"system_prompt": case.policy}
                        )
                        response.raise_for_status()
                    rotation = (repeat + cases.index(case)) % len(arms)
                    for arm in arms[rotation:] + arms[:rotation]:
                        engine = VoiceEngineEnum.CASCADE if arm is HandlerArm.CASCADE else VoiceEngineEnum.REALTIME
                        with patch.object(CONFIG, "VOICE_ENGINE", engine):
                            async with db_context() as db:
                                workspace_id = await db.scalar(
                                    select(Assistant.workspace_id).where(Assistant.id == UUID(assistant_id))
                                )
                                config = await CallService(db).load_assistant_config(UUID(assistant_id), workspace_id)
                        if config is None:
                            raise RuntimeError("Owned assistant configuration is missing")
                        (output / f"config-{case.name}-{repeat}-{arm}.json").write_text(
                            config.model_dump_json(indent=2)
                        )
                        row = {
                            "identity": f"{case.name}-{repeat}-{arm}",
                            "case": case.name,
                            "repeat": repeat,
                            "arm": arm,
                            "timezone": CONFIG.TIMEZONE,
                            "turns": [],
                            "cascade_trace": [],
                            "control_trace": [],
                            "error": None,
                            "input_sha256": [hashlib.sha256(pcm).hexdigest() for pcm in clips[case.name]],
                        }
                        rows.append(row)
                        save()
                        try:
                            async with asyncio.timeout(HANDLER_CALL_LIMIT):
                                await handler_journey(config, case, clips[case.name], arm, row, output)
                        except asyncio.CancelledError:
                            row["error"] = "Run cancelled"
                            save()
                            raise
                        except Exception as exc:
                            row["error"] = "".join(traceback.format_exception(exc))
                        row["checks"] = handler_checks(case, row)
                        save()
                        print(
                            json.dumps(
                                {key: row[key] for key in ("identity", "error", "checks", "turns")}, ensure_ascii=False
                            ),
                            flush=True,
                        )
        finally:
            try:
                client.headers.update(await asyncio.to_thread(get_auth_headers, API_BASE_URL))
            except Exception as exc:
                manifest["cleanup_auth_error"] = f"{type(exc).__name__}: {exc}"
            for kind, identity in sorted(
                manifest["owned"], key=lambda owned: {"teams": 0, "assistants": 1, "knowledge": 2}[owned[0]]
            ):
                try:
                    response = await client.delete(f"/api/{kind}/{identity}")
                    manifest["cleanup"][identity] = response.status_code
                except Exception as exc:
                    manifest["cleanup"][identity] = str(exc)
                save()
            manifest["source_unchanged"] = sources_unchanged(sources)
            manifest["finished_at"] = datetime.now(UTC).isoformat()
            manifest["unstarted_attempts"] = manifest["planned_attempts"] - len(rows)
            save()
    if not manifest["source_unchanged"] or any(status not in {204, 404} for status in manifest["cleanup"].values()):
        raise RuntimeError("Source freeze or fixture cleanup failed; see manifest")
    return rows
