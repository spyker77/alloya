import asyncio
import base64
import os
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

import httpx2
import numpy as np
import orjson
from openai.types.chat import ChatCompletion
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, VOICE_BASE_HZ
from tests.handlers._generation import CompletionStream, completion_response, sentence_request

CONVERSATION_TURN_TOOL_NAME = "conversation_turn"
ECHO_WINDOW_S = 2.0
SPOKEN_LEDGER = os.environ.get("FAKE_SPOKEN_LEDGER", "")
CLASSIFIER_URL = os.environ.get("FAKE_CLASSIFIER_URL", "http://fake-classifier:9102")
SYNTHETIC_TONES_HZ = (VOICE_BASE_HZ, INJECTED_VOICE_HZ, REPLY_VOICE_HZ)
TONE_HALF_WIDTH_HZ = 25.0
CALLER_RMS_FLOOR = 300.0
BUFFER_CAP_BYTES = 24000 * 2 * 180
PROVIDER_RATE = 24000
DEFAULT_AUDIO_MS = 60
REPLY_FRAME_MS = 20
REPLY_FRAME_BYTES = PROVIDER_RATE * 2 * REPLY_FRAME_MS // 1000
FAULT_WAIT_S = 35.0
INTROSPECTION_PORT = 9102
INSTRUCTIONS_PATH = "/instructions"
SHAPE_PATH = "/shape"

GREETING_CHUNKS = ("Здравствуйте! ", "Чем могу ", "помочь?")
GREETING = "".join(GREETING_CHUNKS)
ANSWER_CHUNKS = ("Секундочку, ", "сейчас ", "помогу.")
ANSWER = "".join(ANSWER_CHUNKS)
FOLLOWUP_ANSWER_CHUNKS = (
    ("Готово, ", "записал ", "заказ."),
    ("Принял, ", "оформляю ", "сейчас."),
    ("Хорошо, ", "добавил ", "в список."),
    ("Уточню ", "детали ", "и вернусь."),
    ("Записал, ", "спасибо ", "большое."),
    ("Понял ", "вас, ", "выполняю."),
    ("Отметил, ", "всё ", "верно."),
)
BARGE_UTTERANCE = "подождите, я вас перебью"
DEFAULT_CALLER_SCRIPT = "переведите в техподдержку"
WAITING_FOLLOWUP = "спасибо, я на линии, жду специалиста"
ORDER_TURNS = [
    "здравствуйте, хочу оформить заказ",
    "да, всё верно, оформляйте",
    "и ещё один заказ, пожалуйста",
    "да, я подтверждаю",
    "запишите, пожалуйста, ещё раз",
    "повторите заказ, пожалуйста",
    "и последний заказ",
    "хорошо, спасибо",
]
NAMED_SCRIPTS = {
    "1": [DEFAULT_CALLER_SCRIPT],
    "wordless": [DEFAULT_CALLER_SCRIPT, "", "", "", ""],
    "waiting": [DEFAULT_CALLER_SCRIPT, WAITING_FOLLOWUP],
    "orders": ORDER_TURNS,
    "echo": [ORDER_TURNS[0], IDLE_REENGAGE_LINE],
    "barge": [DEFAULT_CALLER_SCRIPT, BARGE_UTTERANCE],
}


class FaultEnum(StrEnum):
    SILENT = "silent"
    EMPTY_COMPLETION = "empty_completion"
    FAILED = "failed"


@dataclass(frozen=True)
class SessionShape:
    fault: str = ""
    fault_count: int | None = None
    script: str = ""
    tool_calls: str = ""
    audio_ms: int = DEFAULT_AUDIO_MS
    audible: bool = False
    stream_ms: int = 0
    action: str = "stay"

    @classmethod
    def parse(cls, payload: dict) -> "SessionShape":
        unknown = set(payload) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown shape fields: {sorted(unknown)}")
        merged = {**asdict(cls()), **payload}
        for name in ("audio_ms", "stream_ms"):
            merged[name] = int(merged[name])
        if merged["fault_count"] is not None:
            merged["fault_count"] = int(merged["fault_count"])
        shape = cls(**merged)
        if shape.fault and shape.fault not in FaultEnum:
            raise ValueError(f"unknown generation fault: {shape.fault}")
        if shape.fault_count is not None and shape.fault_count < 1:
            raise ValueError("fault_count must be positive")
        if not 1 <= shape.audio_ms <= 60000 or not 0 <= shape.stream_ms <= 1000:
            raise ValueError("synthesis duration or pacing is out of bounds")
        if type(shape.audible) is not bool or shape.action not in ("stay", "end", "escalate"):
            raise ValueError("invalid speech/control shape")
        parse_tool_calls(shape.tool_calls)
        return shape

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ScriptedToolCall:
    name: str
    arguments: dict
    chain: bool = False


def parse_tool_calls(raw: str) -> list[ScriptedToolCall]:
    if not raw:
        return []
    entries = orjson.loads(raw)
    if not isinstance(entries, list):
        raise ValueError("tool_calls must be a JSON array")
    calls = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
            raise ValueError("scripted tool call needs a name")
        arguments, chain = entry.get("arguments", {}), entry.get("chain", False)
        if not isinstance(arguments, dict) or type(chain) is not bool:
            raise ValueError("invalid scripted tool arguments/chain")
        calls.append(ScriptedToolCall(entry["name"], arguments, chain))
    return calls


def caller_speech_present(pcm: bytes, sample_rate: int = PROVIDER_RATE) -> bool:
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float64)
    if len(samples) < sample_rate // 10:
        return False
    spectrum = np.abs(np.fft.rfft(samples)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1 / sample_rate)
    voice_band = (freqs >= 80) & (freqs <= 3600)
    synthetic = np.zeros_like(freqs, dtype=bool)
    for tone in SYNTHETIC_TONES_HZ:
        synthetic |= np.abs(freqs - tone) <= TONE_HALF_WIDTH_HZ
    residual_energy = spectrum[voice_band & ~synthetic].sum() / len(samples)
    residual_rms = np.sqrt(residual_energy / len(samples) * 2) if residual_energy > 0 else 0.0
    return bool(residual_rms > CALLER_RMS_FLOOR)


def spoken_clip_at(now: float, ledger_path: str = SPOKEN_LEDGER) -> str:
    if not ledger_path or not Path(ledger_path).exists():
        return ""
    for line in reversed(Path(ledger_path).read_text().splitlines()):
        entry = orjson.loads(line)
        if entry.get("voiced") and entry["at"] <= now <= entry["at"] + entry["seconds"] + ECHO_WINDOW_S:
            return entry["text"]
    return ""


def recognized_own_speech(pcm: bytes, rate: int) -> tuple[str, list[dict]]:
    if not SPOKEN_LEDGER or not Path(SPOKEN_LEDGER).exists():
        return "", []
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
    if not len(samples) or np.sqrt(np.mean(samples**2)) < 100:
        return "", []
    spectrum = np.abs(np.fft.rfft(samples))
    frequencies = np.fft.rfftfreq(len(samples), 1 / rate)
    tone = max(
        (INJECTED_VOICE_HZ, REPLY_VOICE_HZ),
        key=lambda hz: spectrum[np.abs(frequencies - hz) <= TONE_HALF_WIDTH_HZ].sum(),
    )
    now = time.time()
    for line in reversed(Path(SPOKEN_LEDGER).read_text().splitlines()):
        entry = orjson.loads(line)
        if not entry.get("voiced") or entry.get("voice_hz", INJECTED_VOICE_HZ) != tone:
            continue
        if not entry["at"] <= now <= entry["at"] + entry["seconds"] + ECHO_WINDOW_S:
            continue
        tokens = entry["text"].split()
        duration_ms = entry["seconds"] * 1000
        heard_ms = len(pcm) * 1000 / (rate * 2)
        words = [
            {
                "text": token,
                "start_ms": round(index * duration_ms / len(tokens)),
                "end_ms": round((index + 1) * duration_ms / len(tokens)),
            }
            for index, token in enumerate(tokens)
            if (index + 1) * duration_ms / len(tokens) <= heard_ms
        ]
        return " ".join(word["text"] for word in words), words
    return "", []


class FakeYandex:
    def __init__(self) -> None:
        self.configure(SessionShape())

    def configure(self, shape: SessionShape) -> None:
        self.shape = shape
        self.scripts = NAMED_SCRIPTS.get(shape.script, [shape.script] if shape.script else [])
        self.tool_calls = parse_tool_calls(shape.tool_calls)
        self.script_idx = self.tool_idx = self.answered = self.faulted = 0
        self.transcripts: list[dict] = []
        self.replies: list[dict] = []
        self.requests: list[dict] = []
        self.session_instructions: list[str] = []
        self.handled_inputs: set[str] = set()
        self.tool_results: dict[str, str] = {}
        self.tool_requests: dict[str, dict] = {}
        self.pending_chain: tuple[ScriptedToolCall, set[str]] | None = None
        self.answers: dict[str, str] = {}

    def status(self) -> dict:
        return {
            "shape": self.shape.as_dict(),
            "faulted": self.faulted,
            "answered": self.answered,
            "transcripts": self.transcripts,
            "replies": self.replies,
            "requests": self.requests,
        }

    def recognize(self, pcm: bytes, rate: int) -> dict:
        caller = caller_speech_present(pcm, rate)
        words = []
        if caller and self.script_idx < len(self.scripts):
            text = self.scripts[self.script_idx]
            self.script_idx += 1
        else:
            text, words = ("", []) if caller else recognized_own_speech(pcm, rate)
        evidence = {
            "at": time.monotonic(),
            "text": text,
            "caller": caller and bool(text),
            "item_id": f"stt_{uuid4().hex}",
            "words": words,
        }
        self.transcripts.append(evidence)
        return evidence

    def outcome(self, body: dict) -> tuple[dict, str | None]:
        self.requests.append(body)
        instructions = body.get("instructions", "")
        inputs = body.get("messages") or []
        if isinstance(inputs, str):
            inputs = [{"role": "user", "content": inputs}]
        instructions += "\n" + "\n".join(
            str(item.get("content", "")) for item in inputs if item.get("role") in ("system", "developer")
        )
        self.session_instructions.append(instructions)
        serialized = orjson.dumps(inputs).decode()
        caller = next(
            (event for event in reversed(self.transcripts) if event["caller"] and event["text"] in serialized),
            None,
        )
        previous_results = set(self.tool_results)
        for item in inputs:
            if item.get("role") == "tool":
                self.tool_results[item["tool_call_id"]] = item["content"]
            elif item.get("role") == "assistant":
                for call in item.get("tool_calls", []):
                    self.tool_requests[call["id"]] = call["function"]
            elif item.get("role") == "user":
                try:
                    value = orjson.loads(item.get("content", ""))
                except orjson.JSONDecodeError:
                    continue
                if (
                    isinstance(value, dict)
                    and value.get("source") == "Зафиксированный результат обращения к инструменту"
                    and "call_id" in value
                ):
                    self.tool_results[value["call_id"]] = value["result"]
                elif isinstance(value, dict) and value.get("source") == "Зафиксированное обращение к инструменту":
                    self.tool_requests[value["call_id"]] = value
        fresh = caller is not None and caller["item_id"] not in self.handled_inputs
        chain = False
        if self.pending_chain is not None:
            pending, prior = self.pending_chain
            chain = any(
                call_id not in prior
                and call_id in self.tool_requests
                and self.tool_requests[call_id]["name"] == pending.name
                and orjson.loads(self.tool_requests[call_id]["arguments"]) == pending.arguments
                for call_id in set(self.tool_results) - previous_results
            )
        offered = {tool["function"]["name"] for tool in body.get("tools", []) if tool.get("type") == "function"}
        for tool in body.get("tools", []):
            if tool.get("function", {}).get("name") == "external_call":
                offered.update(tool["function"]["parameters"]["properties"]["name"]["enum"])
        if (fresh or chain) and self.tool_idx < len(self.tool_calls):
            scripted = self.tool_calls[self.tool_idx]
            if scripted.name not in offered:
                raise ValueError(f"scripted tool absent from captured catalog: {scripted.name}")
            self.tool_idx += 1
            call_id = f"call_{uuid4().hex}"
            self.pending_chain = (scripted, set(self.tool_requests)) if scripted.chain else None
            if caller:
                self.handled_inputs.add(caller["item_id"])
            return {
                "id": f"fc_{uuid4().hex}",
                "type": "function_call",
                "status": "completed",
                "call_id": call_id,
                "name": scripted.name,
                "arguments": orjson.dumps(scripted.arguments).decode(),
            }, None
        action = self.shape.action if caller else "stay"
        if action != "stay":
            text = ""
        elif caller:
            if caller["item_id"] not in self.answers:
                self.answers[caller["item_id"]] = (
                    ANSWER
                    if self.answered == 0
                    else "".join(FOLLOWUP_ANSWER_CHUNKS[(self.answered - 1) % len(FOLLOWUP_ANSWER_CHUNKS)])
                )
                self.answered += 1
            text = self.answers[caller["item_id"]]
            self.handled_inputs.add(caller["item_id"])
        else:
            text = GREETING
        if "4000" in serialized:
            text = "Окрашивание в один тон стоит 4000 рублей."
        response_id = f"resp_{uuid4().hex}"
        self.replies.append(
            {
                "response_id": response_id,
                "input_item_id": caller["item_id"] if caller else None,
                "text": text,
                "completed": False,
            }
        )
        if CONVERSATION_TURN_TOOL_NAME not in offered and not sentence_request(body):
            return {
                "id": f"msg_{uuid4().hex}",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }, response_id
        return {
            "id": f"fc_{uuid4().hex}",
            "type": "function_call",
            "status": "completed",
            "call_id": f"call_{uuid4().hex}",
            "name": CONVERSATION_TURN_TOOL_NAME,
            "arguments": orjson.dumps(
                {
                    "basis": "Условия компании учтены",
                    "callback": None,
                    "action": action,
                    "actions": [],
                    "intent": "question" if action == "stay" else "other",
                    "speech": text,
                }
            ).decode(),
        }, response_id


async def chat_completion(fake: FakeYandex, body: dict) -> dict:
    fault = fake.shape.fault
    eligible = fault == FaultEnum.SILENT or any(event["caller"] for event in fake.transcripts)
    active = fault and eligible and (fake.shape.fault_count is None or fake.faulted < fake.shape.fault_count)
    if active:
        fake.faulted += 1
    if active and fault == FaultEnum.SILENT:
        await asyncio.sleep(FAULT_WAIT_S)
    if active and fault == FaultEnum.FAILED:
        fake.requests.append(body)
        raise RuntimeError("injected generation failure")
    if active and fault == FaultEnum.EMPTY_COMPLETION:
        fake.requests.append(body)
        message = {"role": "assistant", "content": "", "tool_calls": []}
        finish_reason = "stop"
    else:
        output, _ = fake.outcome(body)
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": output["call_id"],
                    "type": "function",
                    "function": {"name": output["name"], "arguments": output["arguments"]},
                }
            ],
        }
        finish_reason = "tool_calls"
    return {
        "id": f"chatcmpl_{uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body["model"],
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
    }


def build_app(fake: FakeYandex) -> Starlette:
    async def completions(request: Request) -> Response:
        body = await request.json()
        if sentence_request(body) or any(
            tool.get("function", {}).get("name") == CONVERSATION_TURN_TOOL_NAME for tool in body.get("tools", [])
        ):
            if body.get("stream") and not sentence_request(body):
                return JSONResponse({"error": "native generation uses non-streaming Chat Completions"}, status_code=400)
            try:
                completion = await chat_completion(fake, body)
            except RuntimeError as exc:
                return JSONResponse({"error": {"message": str(exc), "type": "server_error"}}, status_code=500)
            if not sentence_request(body):
                return JSONResponse(completion)
            response = completion_response(ChatCompletion.model_validate(completion), body)
            if isinstance(response, CompletionStream):

                async def events():
                    async with response:
                        async for chunk in response:
                            yield b"data: " + orjson.dumps(chunk.model_dump(exclude_none=True)) + b"\n\n"
                        yield b"data: [DONE]\n\n"

                return StreamingResponse(events(), media_type="text/event-stream")
            return JSONResponse(response.model_dump(exclude_none=True))
        async with httpx2.AsyncClient(timeout=10) as client:
            result = await client.post(f"{CLASSIFIER_URL}/v1/chat/completions", json=body)
            result.raise_for_status()
            return JSONResponse(result.json())

    async def shape(request: Request) -> JSONResponse:
        if request.method == "POST":
            try:
                fake.configure(SessionShape.parse(await request.json()))
            except (ValueError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(fake.status())

    async def instructions(request: Request) -> JSONResponse:
        return JSONResponse({"instructions": fake.session_instructions})

    async def recognize(request: Request) -> JSONResponse:
        body = await request.json()
        pcm = base64.b64decode(body["audio"], validate=True)
        if len(pcm) > BUFFER_CAP_BYTES or body["sample_rate"] not in (8000, 16000, 24000, 48000):
            return JSONResponse({"error": "recognition input out of bounds"}, status_code=400)
        return JSONResponse(fake.recognize(pcm, body["sample_rate"]))

    async def synthesis(request: Request) -> JSONResponse:
        body = await request.json()
        text = body["text"]
        matches = [reply for reply in fake.replies if reply["text"] == text]
        if body.get("completed") and matches:
            matches[-1]["completed"] = True
        return JSONResponse({"shape": fake.shape.as_dict(), "text": text})

    return Starlette(
        routes=[
            Route("/v1/chat/completions", completions, methods=["POST"]),
            Route(SHAPE_PATH, shape, methods=["GET", "POST"]),
            Route(INSTRUCTIONS_PATH, instructions),
            Route("/recognize", recognize, methods=["POST"]),
            Route("/synthesis", synthesis, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    import sys

    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else INTROSPECTION_PORT
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    uvicorn.run(build_app(FakeYandex()), host=host, port=port, log_level="warning")
