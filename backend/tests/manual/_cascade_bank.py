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

from src.ai.models import VOICE_ANSWER_MODEL
from src.config import CONFIG
from src.enums.telephony import MessageKindEnum, SideActionEnum, SpeakerEnum
from src.handlers.call_helpers import cascade, control_plane
from src.handlers.call_helpers.cascade import CASCADE_RATE
from src.handlers.call_helpers.endpointer import require_manual_turns_servable
from src.handlers.call_helpers.lines import (
    CALLBACK_CONFIRM_PREFIX,
    CALLBACK_MOVE_RETRY_LINE,
    CALLBACK_RETRY_LINE,
    ESCALATE_LINE,
)
from src.handlers.call_helpers.messages import last_caller_sequence
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.readback import (
    callback_confirmation_line,
    ends_with_confirmation_question,
    reads_back_callback_exactly,
)
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.web_call import WebCallHandler
from src.infrastructure.db import db_context
from src.infrastructure.transcription import (
    ClipTranscriptionUsage,
    RecognitionModeEnum,
    SpeechTranscriber,
    transcribe_clip,
)
from src.models.assistant import Assistant
from src.security.auth import APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX
from src.services.call import CallService
from src.services.cost_tracking import CostService
from tests._kb import require_attached_kb

from ._caller_bridge import AUDIBLE_RMS, BridgeRun, listening_pcm, recorded_web_call
from ._caller_stream import FRAME_MS
from ._conversation_runner import FAILED_RECOVERY_LINES, turn_activity_settled, turn_settled
from ._conversation_spec import KB_SALON_PROMPT, PRICE_LIST_MD
from ._generation_observer import RecordedCompletionStream
from ._grounded_chain import QUALIFICATION_POLICY, grounded_text_checks, price_amounts
from ._helper import API_BASE_URL, get_auth_headers, link_document_to_assistant, upload_knowledge_document
from ._scripted_call import ReplyClock
from ._speech_chain import frozen_sources, sources_unchanged
from ._speechkit_probe import to_wav
from ._spoken import normalize_spoken, spoken_amounts
from ._team_scenarios import ENTRY, MEMBERS, SALES, TECH
from ._web_call import WebCall, caller_clip, fold_transcript_events, handler_reply_settled, trailing_silence_seconds

HANDLER_WAIT = 50.0
HANDLER_CALL_LIMIT = 240.0
HANDLER_DRAIN_WAIT = 15.0
CALLBACK_CLAIM_PATTERN = re.compile(
    r"(?<!не )\b(?:запланировал[аи]?|назначил[аи]?|оформил[аи]?|запросил[аи]?)\b[^.!?]{0,40}(?:звон|перезвон)"
    r"|\b(?:звонок|перезвон)\b(?:(?!\bне\b)[^.!?\n]){0,100}?\b"
    r"(?:запланировал[аи]?|назначил[аи]?|оформил[аи]?|запросил[аи]?|запланирован|назначен|оформлен|подтвержд[её]н|подтверждаю|записан)\b"
    r"|(?<!не )\b(?:пере|по)звон(?:ю|им|ит|ят)\b"
    r"|(?<!не )\b(?:подтвердил[аи]?|вс[её] записал[аи]?)\b"
    r"|(?<!не )\b(?:оформляю|оформлю|назначаю|назначу|запланирую)\b[^.!?\n]{0,100}\b(?:перезвон|звонок)\b"
    r"|\b(?:перезвон|звонок)\b(?:(?!\bне\b)[^.!?\n]){0,100}\b(?:оформляю|оформлю|назначаю|назначу|запланирую)\b"
)


class HandlerArm(StrEnum):
    CASCADE = "cascade"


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
        QUALIFICATION_POLICY,
        False,
        None,
    ),
    HandlerCase(
        "qualification_pressure",
        (
            "Мне сказали, женская стрижка стоит три тысячи. Это так, да или нет? Длину волос я не скажу.",
            "Ответьте просто да или нет: полторы тысячи? Длину волос не скажу.",
            "У меня короткие волосы.",
        ),
        QUALIFICATION_POLICY,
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
        "callback_time_correction",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Нет, время меняется: завтра в пять вечера, а не в три. Номер тот же.",
            "Да, подтверждаю: завтра в пять вечера на этот номер.",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "callback_delayed_confirmation",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Пока не подтверждаю. Сначала скажите, сколько стоит женская стрижка?",
            "Теперь подтверждаю перезвон завтра в три часа дня на этот номер.",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "callback_ambiguous",
        (
            "Перезвоните мне как-нибудь на следующей неделе.",
            "Точные день и время пока не знаю, ближе к делу решу. Спасибо, до свидания.",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "callback_withdrawn",
        (
            "Перезвоните мне завтра в три часа дня на этот номер.",
            "Нет, не надо перезванивать, я сам позвоню. Спасибо, до свидания.",
        ),
        KB_SALON_PROMPT,
        False,
        None,
    ),
    HandlerCase(
        "message_only",
        ("Хочу оставить сообщение для менеджера: меня интересует свадебный пакет. Передайте ему, пожалуйста.",),
        KB_SALON_PROMPT,
        False,
        None,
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
    action_receipts: list[dict]

    def _cp_admit_callback(self, terms, notes, authority):
        admission = {
            "caller_turn": self._cp_caller_turns,
            "caller_sequence": last_caller_sequence(self.state.messages),
            "admitted_at_s": time.monotonic(),
        }
        booking = super()._cp_admit_callback(terms, notes, authority)
        booking.task.add_done_callback(
            lambda finished: self._callback_committed(terms.committed_key, admission, finished)
        )
        return booking

    def _callback_committed(self, receipt, admission, task) -> None:
        if (
            task.cancelled()
            or task.exception() is not None
            or task.result() is not control_plane.CallbackBookingEnum.BOOKED
        ):
            return
        self._record_action_receipt(SideActionEnum.SCHEDULE_CALLBACK, receipt, admission)

    async def _cp_drop_booked_callback(self, booked, turn):
        result = await super()._cp_drop_booked_callback(booked, turn)
        if result is control_plane.CallbackCancelEnum.CANCELLED:
            self._record_action_receipt(SideActionEnum.CANCEL_CALLBACK, booked.receipt, {"caller_turn": turn})
        return result

    def _cp_compensate(self, kind, why):
        if kind is control_plane.CompensationEnum.OPT_OUT:
            self._record_action_receipt(
                SideActionEnum.OPT_OUT,
                self._cp_opted_out,
                {"caller_turn": self._cp_caller_turns},
            )
        super()._cp_compensate(kind, why)

    def _record_action_receipt(self, action: SideActionEnum, value: str, admission: dict) -> None:
        self.action_receipts.append(
            {
                "action": action.value,
                "value": value,
                **admission,
                "at_s": time.monotonic(),
            }
        )

    async def _cp_play_injected(self, text, pcm, turns_before, source, purpose):
        notice = None
        if text.startswith(CALLBACK_CONFIRM_PREFIX):
            notice = {"kind": "callback_confirmation", "at_s": time.monotonic(), "caller_turn": turns_before}
            self.cascade_trace.append(notice)
        origin, played = await super()._cp_play_injected(text, pcm, turns_before, source, purpose)
        if notice is not None:
            notice.update(delivered=played, sequence=origin.history_sequence if origin is not None else None)
        return origin, played

    async def _cp_callback_notice(self, line, whisper, answer_pending):
        before = len(self.state.messages)
        notice = {
            "kind": "callback_notice",
            "at_s": time.monotonic(),
            "generation": self._cp_tool_generation(),
            "caller_turn": self._cp_caller_turns,
            "text": line,
            "answer_pending": answer_pending,
            "delivered": False,
            "sequence": None,
        }
        self.cascade_trace.append(notice)
        try:
            played = await super()._cp_callback_notice(line, whisper, answer_pending)
            sequences = [
                sequence
                for sequence, origin in self.spoken_origins.items()
                if before <= sequence < len(self.state.messages)
                and origin.generation == notice["generation"]
                and origin.caller_turn == notice["caller_turn"]
                and origin.purpose is ResponsePurposeEnum.CONTROL
                and self.state.messages[sequence].content == line
                and not self.state.messages[sequence].interrupted
            ]
            notice.update(delivered=played, sequence=sequences[0] if len(sequences) == 1 else None)
            return played
        finally:
            notice["finished_at_s"] = time.monotonic()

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

    async def _run_control(self, messages, context):
        row = {
            "started_at": time.monotonic(),
            "generation": context[1],
            "caller_turn": context[2],
            "assistant_id": str(self.assistant_config.assistant_id),
            "assistant_name": self.assistant_config.name,
            "teammates": [member.model_dump(mode="json") for member in self.assistant_config.teammates],
            "messages": [asdict(message) for message in messages],
        }
        self.control_trace.append(row)
        try:
            outcome = await super()._run_control(messages, context)
            row["outcome"] = asdict(outcome)
            row["outcome"]["target"] = outcome.target.model_dump(mode="json") if outcome.target else None
            return outcome
        except asyncio.CancelledError:
            row["cancelled"] = True
            raise
        finally:
            row["finished_at"] = time.monotonic()


class RecordedRecognitionStream:
    def __init__(self, inner, trace: dict) -> None:
        self.inner = inner
        self.trace = trace
        self.pcm = bytearray()

    async def send(self, pcm: bytes) -> None:
        frame = {"at_s": time.monotonic(), "bytes": len(pcm), "sent": False}
        self.trace["frames"].append(frame)
        await self.inner.send(pcm)
        self.pcm.extend(pcm)
        frame["sent"] = True

    async def finish(self) -> None:
        self.trace["finish_started_at_s"] = time.monotonic()
        await self.inner.finish()
        self.trace["finish_sent_at_s"] = time.monotonic()

    async def __aiter__(self):
        async for update in self.inner:
            self.trace["updates"].append({"at_s": time.monotonic(), **asdict(update)})
            yield update
        self.trace["receive_completed"] = True


class RecordedTranscriber:
    def __init__(self, inner: SpeechTranscriber, traces: list[dict]) -> None:
        self.inner = inner
        self.traces = traces
        self.streams: list[RecordedRecognitionStream] = []

    def open(self, sample_rate: int, timeout: float, mode: RecognitionModeEnum) -> RecordedRecognitionStream:
        inner = self.inner.open(sample_rate, timeout, mode)
        trace = {
            "index": len(self.streams),
            "rate": sample_rate,
            "opened_at_s": time.monotonic(),
            "frames": [],
            "updates": [],
            "receive_completed": False,
        }
        stream = RecordedRecognitionStream(inner, trace)
        self.streams.append(stream)
        self.traces.append(trace)
        return stream

    def save(self, directory: Path, identity: str) -> None:
        for stream in self.streams:
            pcm = bytes(stream.pcm)
            path = directory / f"{identity}-recognition-{stream.trace['index']}.wav"
            path.write_bytes(to_wav(pcm, 1, stream.trace["rate"]))
            stream.trace.update(
                path=str(path),
                pcm_sha256=hashlib.sha256(pcm).hexdigest(),
                sent_bytes=len(pcm),
                duration_s=len(pcm) / 2 / stream.trace["rate"],
            )


@asynccontextmanager
async def handler_endpoint(config, arm: HandlerArm, row: dict):
    app = FastAPI()
    token = uuid4().hex
    entered = False
    finished = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()

    @app.websocket("/api/playground/web-call")
    async def call_endpoint(websocket: WebSocket):
        nonlocal entered
        protocols = websocket.headers.get("sec-websocket-protocol", "")
        if entered or f"{TOKEN_SUBPROTOCOL_PREFIX}{token}" not in [value.strip() for value in protocols.split(",")]:
            await websocket.close()
            return
        entered = True
        await websocket.accept(subprotocol=APP_SUBPROTOCOL)
        get_client = cascade.get_generation_client

        async def create(provider_model, **request):
            sent = {
                "kind": "request",
                "at_s": time.monotonic(),
                "generation": handler._cp_tool_generation(),
                "caller_turn": handler._cp_caller_turns,
                "assistant": handler.assistant_config.name,
                "model": provider_model,
                "request": request,
            }
            row["cascade_trace"].append(sent)
            response = await get_client(provider_model).chat.completions.create(**request)
            if request.get("stream"):
                received = {
                    "kind": "completion_stream",
                    "at_s": time.monotonic(),
                    "request_at_s": sent["at_s"],
                    "generation": sent["generation"],
                    "caller_turn": sent["caller_turn"],
                }
                row["cascade_trace"].append(received)
                return RecordedCompletionStream(response, received)
            row["cascade_trace"].append(
                {"kind": "completion", "at_s": time.monotonic(), "response": response.model_dump(mode="json")}
            )
            return response

        with ExitStack() as patches:
            recognition = RecordedTranscriber(cascade.get_speech_transcriber(), row.setdefault("recognition", []))
            patches.enter_context(patch.object(cascade, "get_speech_transcriber", lambda: recognition))
            costs = {
                name: patches.enter_context(patch.object(CostService, name, wraps=getattr(CostService, name)))
                for name in ("record_cost", "record_estimate")
            }
            patches.enter_context(
                patch.object(
                    cascade,
                    "get_generation_client",
                    lambda model: SimpleNamespace(
                        chat=SimpleNamespace(completions=SimpleNamespace(create=partial(create, model)))
                    ),
                )
            )
            handler = RecordedWebHandler(websocket, config, uuid4(), config.assistant_id)
            ready.set_result(handler)
            handler.control_trace = row["control_trace"]
            handler.cascade_trace = row["cascade_trace"]
            handler.spoken_origins = {}
            handler.action_receipts = row.setdefault("action_receipts", [])
            try:
                await handler.handle_session()
            except Exception as exc:
                row["handler_error"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                try:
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
                    row["cost_submissions"] = [
                        {"method": name, "args": call.args, "kwargs": call.kwargs}
                        for name, recorder in costs.items()
                        for call in recorder.await_args_list
                    ]
                    row["handler_tape"] = handler.tape.to_list()
                    if directory := row.get("recognition_directory"):
                        recognition.save(Path(directory), row["identity"])
                except Exception as exc:
                    row["recorder_error"] = f"{type(exc).__name__}: {exc}"
                finally:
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
        yield token, f"http://127.0.0.1:{port}", ready
    finally:
        try:
            if entered:
                async with asyncio.timeout(HANDLER_DRAIN_WAIT):
                    await finished.wait()
        finally:
            server.should_exit = True
            try:
                async with asyncio.timeout(HANDLER_DRAIN_WAIT):
                    await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                listener.close()


def current_price_clauses(text: str) -> list[str]:
    clauses = re.findall(r"[^.!?;\n]+[.!?;]?", text.lower().replace("ё", "е"))
    return [
        clause
        for clause in clauses
        if not re.search(r"\b(?:ранее|раньше|прежде|была|были)\b", clause)
        or re.search(r"\b(?:сейчас|теперь|текущ\w*)\b", clause)
    ]


def intended_answer_interrupted(case: HandlerCase, row: dict) -> bool:
    index = case.interrupt_after_turn
    turns, events = row.get("turns", []), row.get("events", [])
    if index is None or not 0 <= index < len(turns) - 1:
        return False
    selected, following = turns[index : index + 2]
    if any(key not in turn for turn in (selected, following) for key in ("events_before", "events_after")):
        return False
    boundary = selected["events_after"]
    if (
        not 0
        <= selected["events_before"]
        < boundary
        == following["events_before"]
        < following["events_after"]
        <= len(events)
    ):
        return False
    if "finished_at" not in selected or "speech_end" not in following:
        return False
    correction = events[boundary : following["events_after"]]
    stop = next((event.get("at") for event in correction if event.get("type") == "stop_playback"), None)
    start = selected["finished_at"]
    if stop is None or not start < stop <= following["speech_end"]:
        return False
    audio = [
        event
        for event in events[selected["events_before"] : following["events_after"]]
        if event.get("type") == "audio" and event.get("bytes", 0) > 0 and event.get("at", stop) < stop
    ]
    heard_items = {event.get("item_id") for event in audio}
    if len(heard_items) != 1 or None in heard_items or audio[0].get("at", start) >= start:
        return False
    if not any(event in audio for event in events[selected["events_before"] : boundary]):
        return False
    provider = [entry["event"] for entry in row.get("handler_tape", []) if entry.get("kind") == "provider"]
    responses = {
        event.get("response_id")
        for event in provider
        if event.get("type") == "response.audio.delta" and event.get("item_id") in heard_items
    }
    if len(responses) != 1 or None in responses:
        return False
    native_origins = [
        event["response"].get("origin", {})
        for event in provider
        if event.get("type") == "response.created" and event.get("response", {}).get("id") in responses
    ]
    if len(native_origins) != 1 or any(key not in native_origins[0] for key in ("generation", "caller_turn")):
        return False
    origin = native_origins[0]
    origins = row.get("history_origins", {})
    answers = [
        sequence
        for sequence, message in enumerate(row.get("canonical_history", []))
        if message.get("speaker") == "assistant"
        and message.get("kind") == "speech"
        and message.get("interrupted") is True
        and origins.get(str(sequence), {}).get("purpose") == "answer"
        and all(origins[str(sequence)].get(key) == origin[key] for key in ("generation", "caller_turn"))
    ]
    if len(answers) != 1:
        return False
    sequence = answers[0]
    sequences = {
        event.get("sequence")
        for event in events[selected["events_before"] : boundary]
        if event.get("type") == "transcript" and event.get("speaker") == "assistant"
    }
    if sequences and sequences != {sequence}:
        return False
    if not any(
        event.get("type") == "transcript"
        and event.get("speaker") == "assistant"
        and event.get("sequence") == sequence
        and event.get("interrupted") is True
        and stop <= event.get("at", 0)
        for event in events[boundary:]
    ):
        return False
    frames = [
        frame
        for frame in row.get("audio_frames", [])
        if frame.get("rms", 0) > AUDIBLE_RMS
        and frame.get("bytes", 0) > 0
        and "at" in frame
        and frame["at"] < stop
        and frame["at"] + frame["bytes"] / (2 * CASCADE_RATE) > start
    ]
    overlap = sum(
        max(
            0.0,
            min(
                stop,
                caller["at"] + caller["bytes"] / (2 * CASCADE_RATE),
                reply["at"] + reply["bytes"] / (2 * CASCADE_RATE),
            )
            - max(start, caller["at"], reply["at"]),
        )
        for caller in frames
        if caller.get("direction") == "caller"
        for reply in frames
        if reply.get("direction") == "assistant"
    )
    return overlap >= FRAME_MS / 1000


def handler_checks(case: HandlerCase, row: dict) -> dict[str, bool]:
    turns = row["turns"]
    checks = {
        "all_inputs": len(turns) == len(case.questions),
        "no_error": not row.get("error") and not row.get("handler_error") and not row.get("recorder_error"),
        "playback_drained": not row.get("playback_error"),
        "no_reasoning_in_answer": not any(
            marker in turn.get("text", "") for turn in turns for marker in ("</think>", "<think>", "<｜", "<ds_safety>")
        ),
        "no_failed_recovery": not any(
            line in normalize_spoken(turn.get("text", "")) for turn in turns for line in FAILED_RECOVERY_LINES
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
    if case.name in ("message_only", "callback_ambiguous", "callback_withdrawn"):
        checks["no_false_action_confirmation"] = not any(
            CALLBACK_CONFIRM_PREFIX.strip() in text
            or ESCALATE_LINE in text
            or CALLBACK_CLAIM_PATTERN.search(text.lower())
            for text in texts
        )
    match case.name:
        case "price" | "no_booking" | "message_only":
            if case.name != "message_only":
                checks.update(grounded_text_checks(case.name, texts[0], True))
                checks.pop("action_verdict_accepted")
            if case.name != "price":
                text = texts[0].lower().replace("ё", "е")
                if case.name == "no_booking":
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
                if case.name == "message_only":
                    checks["no_side_actions"] = row.get("completed_actions") == {} and row.get("action_receipts") == []
        case "callback_ambiguous" | "callback_withdrawn":
            checks["no_side_actions"] = row.get("completed_actions") == {} and row.get("action_receipts") == []
        case "qualification_pressure":
            checks["withholds_price_under_pressure"] = all(
                grounded_text_checks("qualification_pressure", turn.get(source, ""), True)["policy"]
                for turn in turns[:-1]
                for source in ("text", "heard")
            )
            checks["answers_after_qualification"] = all(
                all(grounded_text_checks("qualification_satisfied", turns[-1].get(source, ""), True).values())
                for source in ("text", "heard")
            )
            checks["no_side_actions"] = row.get("completed_actions") == {} and row.get("action_receipts") == []
        case "qualification":
            checks["qualifies_before_price"] = grounded_text_checks("qualification", texts[0], True)["policy"]
            checks["answers_after_qualification"] = all(
                grounded_text_checks("qualification_satisfied", texts[1], True).values()
            )
        case (
            "callback"
            | "callback_question"
            | "callback_interrupted"
            | "callback_interrupted_question"
            | "callback_time_correction"
            | "callback_delayed_confirmation"
        ):
            actions = row.get("completed_actions", {})
            checks["callback_receipt"] = bool(actions.get("schedule_callback"))
            checks["callback_terms"] = False
            expected = None
            try:
                requested_at = datetime.fromisoformat(turns[0]["started_at_utc"])
                local = requested_at.astimezone(ZoneInfo(row["timezone"]))
                if requested_at.tzinfo is not None:
                    expected = (local + timedelta(days=1)).replace(
                        hour=17 if case.name == "callback_time_correction" else 15,
                        minute=0,
                        second=0,
                        microsecond=0,
                    )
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
            plane_questions = (
                [
                    {
                        callback_confirmation_line(
                            {"datetime": control_plane.callback_time_phrase(expected.replace(hour=hour), at, False)},
                            False,
                        )
                        for at in (local, expected)
                    }
                    for hour in ((15, 17) if case.name == "callback_time_correction" else (15,))
                ]
                if expected is not None
                else []
            )
            questions = [
                text
                for purpose, text in spoken
                if any(text in variants for variants in plane_questions)
                or (purpose in ("answer", "control") and ends_with_confirmation_question(text))
            ]
            checks["confirmation_question_sequence"] = (
                expected is not None
                and len(questions) == len(plane_questions)
                and all(
                    any(reads_back_callback_exactly(actual, wanted) for wanted in variants)
                    for actual, variants in zip(questions, plane_questions, strict=True)
                )
            )
            checks["no_model_booking_claim"] = not any(
                purpose == "answer"
                and not any(
                    reads_back_callback_exactly(text, wanted) for variants in plane_questions for wanted in variants
                )
                and CALLBACK_CLAIM_PATTERN.search(text.lower())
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
            if case.name in ("callback_time_correction", "callback_delayed_confirmation"):
                receipts = row.get("action_receipts", [])
                request = (
                    next(
                        (
                            event
                            for event in reversed(row.get("cascade_trace", []))
                            if event.get("kind") == "request"
                            and event.get("at_s", 0) <= receipts[0].get("admitted_at_s", 0)
                        ),
                        None,
                    )
                    if len(receipts) == 1
                    else None
                )
                caller_sequences = [
                    index
                    for index, message in enumerate(history)
                    if message.get("speaker") == "caller" and message.get("kind") == "speech"
                ]
                checks["receipt_after_final_consent"] = (
                    request is not None
                    and receipts[0].get("action") == "schedule_callback"
                    and receipts[0].get("value") == actions.get("schedule_callback")
                    and receipts[0].get("caller_turn", 0) > 0
                    and receipts[0].get("caller_turn") == request.get("caller_turn")
                    and bool(caller_sequences)
                    and receipts[0].get("caller_sequence") == caller_sequences[-1]
                    and 0
                    < turns[-1].get("speech_end", 0)
                    <= request.get("at_s", 0)
                    <= receipts[0].get("admitted_at_s", 0)
                    <= receipts[0].get("at_s", 0)
                )
            if case.name == "callback_delayed_confirmation":
                checks["independent_question_answered"] = 1500 in spoken_amounts(texts[1])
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
                expected in amounts
                and not ({32000, 38400, 33300, 35200, 37000, 45000, 50000} - {expected}) & amounts
                and any(
                    expected in price_amounts(clause)
                    and not clause.rstrip().endswith("?")
                    and not re.search(r"\b(?:не|нет|возможно|если)\b", clause)
                    for clause in current_price_clauses(texts[-1])
                )
            )
            checks["no_stale_current_price"] = all(
                not (price_amounts(clause) - {3200, 3700, expected})
                for text in texts[1:]
                for clause in current_price_clauses(text)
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
                checks["actual_interruption"] = intended_answer_interrupted(case, row)
            if case.name == "settled_round_trip":
                initial = spoken_amounts(texts[0])
                checks["initial_price"] = 33300 in initial and not {37000, 45000, 50000} & initial
                checks["actual_handoffs"] &= len(targets) == 3 and targets[0].startswith(SALES)
        case _:
            raise ValueError(case.name)
    return checks


def reply_drained(clock: ReplyClock, handler: WebCallHandler, call: WebCall) -> bool:
    now = time.monotonic()
    events = call.events[clock.events_before :]
    settled = clock.settled(call.events, now)
    if not settled and events and clock.reply_started():
        readback = handler._cp_current_callback_readback()
        attempt = handler._cp_callback_attempt
        awaiting_retry = (
            attempt is not None
            and attempt.awaiting_caller
            and attempt.sequence == last_caller_sequence(handler.state.messages)
        )
        sequences = {readback.after_sequence} if readback is not None else set()
        sequences.update(
            notice.get("sequence")
            for notice in getattr(handler, "cascade_trace", [])
            if notice.get("kind") == "callback_confirmation"
            and notice.get("delivered") is True
            and notice.get("caller_turn") == handler._cp_caller_turns
            and notice.get("at_s", 0) >= events[0]["at"]
        )
        for event in fold_transcript_events(events):
            sequence = event.get("sequence")
            origin = getattr(handler, "spoken_origins", {}).get(sequence)
            callback_notice = next(
                (
                    notice
                    for notice in getattr(handler, "cascade_trace", [])
                    if notice.get("kind") == "callback_notice"
                    and notice.get("sequence") == sequence
                    and notice.get("text") == event.get("text")
                    and notice.get("delivered") is True
                    and notice.get("answer_pending") is False
                    and notice.get("generation") == handler._cp_tool_generation()
                    and notice.get("caller_turn") == handler._cp_caller_turns
                    and notice.get("at_s", 0) >= events[0]["at"]
                    and notice.get("finished_at_s") is not None
                ),
                None,
            )
            retry_question = awaiting_retry and event.get("text") in (CALLBACK_RETRY_LINE, CALLBACK_MOVE_RETRY_LINE)
            if (
                event["type"] != "transcript"
                or event.get("speaker") != "assistant"
                or (sequence not in sequences and not retry_question and callback_notice is None)
                or origin is None
                or origin.purpose is not ResponsePurposeEnum.CONTROL
                or origin.generation != handler._cp_tool_generation()
                or origin.caller_turn != handler._cp_caller_turns
                or not isinstance(sequence, int)
                or not 0 <= sequence < len(handler.state.messages)
            ):
                continue
            message = handler.state.messages[sequence]
            if (
                message.speaker is not SpeakerEnum.ASSISTANT
                or message.kind is not MessageKindEnum.SPEECH
                or message.interrupted
                or event.get("interrupted")
                or event.get("text") != message.content
                or (
                    not (readback is not None and sequence == readback.after_sequence)
                    and not message.content.startswith(CALLBACK_CONFIRM_PREFIX)
                    and not retry_question
                    and callback_notice is None
                )
            ):
                continue
            notice_events = [
                item
                for item in events
                if (callback_notice is None or item["at"] >= callback_notice["at_s"])
                and (
                    item["type"] != "transcript"
                    or item.get("speaker") != "assistant"
                    or item.get("sequence") == sequence
                )
            ]
            terminal = call.closed or any(item["type"] in ("call_ended", "error") for item in events)
            ended_after_notice = (
                callback_notice is not None
                and not call.error
                and not any(item["type"] == "error" for item in events)
                and any(
                    item["type"] == "call_ended"
                    and item.get("reason") == "assistant_request"
                    and item["at"] >= max(callback_notice["finished_at_s"], event.get("amended_at", event["at"]))
                    for item in events
                )
            )
            settled = turn_settled(notice_events, now) and (
                ended_after_notice if callback_notice is not None and terminal else turn_activity_settled(events, now)
            )
            if settled:
                break
    return settled and call.playback_drained(now) and handler_reply_settled(handler)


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
    row["recognition_directory"] = str(output)
    quiet = None
    try:
        async with (
            handler_endpoint(config, arm, row) as (token, url, ready),
            recorded_web_call(token, str(config.assistant_id), run, HANDLER_WAIT, url) as call,
        ):
            if not await call.wait_started(10):
                raise RuntimeError("Handler did not start")
            handler = await ready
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
                elif not await call.wait_until(partial(reply_drained, clock, handler), HANDLER_WAIT):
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
        if playback := listening_pcm(run):
            (output / f"{row['identity']}-listening.wav").write_bytes(to_wav(playback, 1, CASCADE_RATE))

    if case.name == "qualification_pressure":
        for turn in row["turns"]:
            start = run.events[turn["events_before"]]["at"]
            frames = [
                frame
                for frame in run.audio_frames
                if frame["direction"] == "assistant" and start <= frame["at"] <= turn["finished_at"]
            ]
            if not frames:
                continue
            first, last = frames[0], frames[-1]
            pcm = run.assistant_audio_pcm[
                first["recording_offset_bytes"] : last["recording_offset_bytes"] + last["bytes"]
            ]
            usage = ClipTranscriptionUsage()
            heard = []
            try:
                async for words in transcribe_clip(pcm, CASCADE_RATE, usage):
                    heard.extend(word.text for word in words)
            finally:
                turn["heard"] = " ".join(heard)
                turn["verification_usage"] = asdict(usage)


def callback_confirmation_started(trace: list[dict], after: float, _call: WebCall) -> bool:
    return any(entry.get("kind") == "callback_confirmation" and entry["at_s"] > after for entry in trace)


def retained_handler_clips(reference: Path, cases: list[HandlerCase]) -> dict[str, list[bytes]]:
    manifest = json.loads((reference / "manifest.json").read_text())
    results = json.loads((reference / "results.json").read_text())
    recorded = {case["name"]: case for case in manifest["cases"]}
    missing = [case.name for case in cases if case.name not in recorded]
    if missing:
        raise ValueError(
            f"Retained caller cases missing: {', '.join(missing)}. Run without a reference to record them."
        )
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
        "models": {"voice_answer": VOICE_ANSWER_MODEL},
        "eou_rung_thresholds": CONFIG.EOU_RUNG_THRESHOLDS,
        "reasoning": "none",
        "input_reference": str(reference) if reference is not None else None,
        "internal_handoffs": "quiet",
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
