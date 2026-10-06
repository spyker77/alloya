import array
import asyncio
import base64
import logging
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

import orjson
import websockets
from websockets.asyncio.client import ClientConnection

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL
from src.ai.prompt_assembler import assemble_system_prompt, with_tool_capabilities
from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.config import CONFIG
from src.enums.telephony import MessageContentTypeEnum, MessageKindEnum, MessageRoleEnum, SpeakerEnum
from src.handlers.call_helpers.lines import ROUTE_UNAVAILABLE_LINE
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.session import wire_tools
from src.handlers.call_helpers.tool_classification import WRITES_EXTERNAL_KEY, classify_tools
from src.infrastructure.yandex import YANDEX_DATA_LOGGING_OFF
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
BASELINE_REALTIME_MODEL = "speech-realtime-max-tts-live"
BASELINE_REPLY_DELAY_MS = 150
YANDEX_REALTIME_BASE_URL = os.getenv("YANDEX_REALTIME_BASE_URL", "wss://ai.api.cloud.yandex.net").rstrip("/")
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"


@dataclass(frozen=True)
class RealtimeWsConstants:
    OPEN_TIMEOUT: float = 10.0
    PING_INTERVAL: float = 20.0
    PING_TIMEOUT: float = 20.0
    CLOSE_TIMEOUT: float = 5.0
    CONNECT_ATTEMPTS: int = 3
    CONNECT_RETRY_BACKOFF: float = 0.5


REALTIME_WS = RealtimeWsConstants()


WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"


def conversation_message(role: MessageRoleEnum, content_type: MessageContentTypeEnum, text: str) -> dict:
    return {
        "type": "conversation.item.create",
        "item": {"type": "message", "role": role, "content": [{"type": content_type, "text": text}]},
    }


def context_item(text: str) -> dict:
    return conversation_message(MessageRoleEnum.USER, MessageContentTypeEnum.INPUT_TEXT, text)


@dataclass(frozen=True)
class StandingWhisper:
    text: str
    after_rows: int
    caller_turn: int


KB_LACK = r"(?:нет|не\s+распола\w*|не\s+наш(?:л\w*|[ёе]л)|не\s+содерж\w*|отсутств\w*)"


KB_SUBJECT = r"(?:информаци\w*|данн\w*|сведени\w*)"


KB_FACT_DENIAL = (
    rf"не\s+подскаж\w*"
    rf"|затрудня\w*\s+(?:сказать|ответить)"
    rf"|не\s+(?:с)?могу\s+(?:назвать|сказать|подсказать)"
    rf"|(?:назвать|сказать|подсказать)\s+не\s+(?:с)?могу"
    rf"|не\s+владе\w*\s+(?:так\w*\s+)?информаци\w*"
    rf"|{KB_LACK}\s+(?:так\w*\s+)?{KB_SUBJECT}"
    rf"|{KB_SUBJECT}[^.!?]{{0,40}}?{KB_LACK}"
    rf"|баз\w*\s+знаний[^.!?]{{0,80}}?{KB_LACK}"
    rf"|не\s+зна\w+"
    rf"|не\s+в\s+курсе"
    rf"|не\s+(?:с)?могу\s+ответить"
    rf"|ответить\s+не\s+(?:с)?могу"
    rf"|не\s+наш(?:л\w*|[ёе]л)\s+ничего"
    rf"|ничего\s+не\s+наш(?:л\w*|[ёе]л)"
    rf"|{KB_SUBJECT}[^.!?]{{0,40}}?ничего\s+нет"
    rf"|ничего\s+нет[^.!?]{{0,40}}?{KB_SUBJECT}"
    rf"|(?:у\s+нас\s+|тут\s+)?(?:про|об?)\s+[^.!?]{{0,40}}?ничего\s+нет"
)


KB_CLARIFICATION = (
    r"не\s+совсем\s+понял\w*"
    r"|не\s+понял\w*[^.!?]{0,50}?(?:что\s+вы\s+имеете\s+в\s+виду|(?:ваш\w*\s+)?вопрос)"
)


KB_FACT_DENIAL_PATTERN = re.compile(KB_FACT_DENIAL, re.IGNORECASE)


KB_CLARIFICATION_PATTERN = re.compile(KB_CLARIFICATION, re.IGNORECASE)


KB_DENIAL_PATTERN = re.compile(f"{KB_FACT_DENIAL}|{KB_CLARIFICATION}", re.IGNORECASE)


def yandex_connection_params(model: str) -> tuple[str, dict]:
    url = f"{YANDEX_REALTIME_BASE_URL}/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}/latest"
    return url, {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}", **YANDEX_DATA_LOGGING_OFF}


def openai_connection_params(model: str) -> tuple[str, dict]:
    return f"wss://api.openai.com/v1/realtime?model={model}", {"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"}


TELEPHONY_AUDIO_FORMAT = {"type": "audio/pcmu"}


BROWSER_AUDIO_FORMAT = {"type": "audio/pcm", "rate": 24000}


def build_openai_session_update(
    model: str,
    voice: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
    arm_turn_detection: bool,
    audio_format: dict,
) -> dict:
    audio_input: dict = {"format": audio_format, "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL}}
    if arm_turn_detection:
        audio_input["turn_detection"] = turn_detection
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_input,
                "output": {"format": audio_format, "voice": voice},
            },
            "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
            "tools": wire_tools(tools),
        },
    }


def build_yandex_session_update(
    voice: str,
    amplua: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
    arm_turn_detection: bool,
) -> dict:
    audio_input: dict = {"format": {"type": "audio/pcm", "rate": 24000}}
    if arm_turn_detection:
        audio_input["turn_detection"] = turn_detection
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_input,
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": voice,
                    "role": amplua,
                },
            },
            "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
            "tools": wire_tools(tools),
        },
    }


def _is_transient_connect_error(e: Exception) -> bool:
    if isinstance(e, TimeoutError):
        return False
    if isinstance(e, websockets.exceptions.InvalidStatus):
        return e.response.status_code == 429 or e.response.status_code >= 500
    return isinstance(e, OSError)


async def connect_realtime_ws(ws_url: str, ws_headers: dict) -> ClientConnection:
    for attempt in range(1, REALTIME_WS.CONNECT_ATTEMPTS + 1):
        try:
            return await websockets.connect(
                ws_url,
                additional_headers=ws_headers,
                open_timeout=REALTIME_WS.OPEN_TIMEOUT,
                ping_interval=REALTIME_WS.PING_INTERVAL,
                ping_timeout=REALTIME_WS.PING_TIMEOUT,
                close_timeout=REALTIME_WS.CLOSE_TIMEOUT,
                max_size=None,
            )
        except Exception as e:
            if attempt == REALTIME_WS.CONNECT_ATTEMPTS or not _is_transient_connect_error(e):
                raise
            logger.warning(f"Realtime session open failed (attempt {attempt}/{REALTIME_WS.CONNECT_ATTEMPTS}): {e}")
            await asyncio.sleep(REALTIME_WS.CONNECT_RETRY_BACKOFF * attempt)
    raise RuntimeError("unreachable")


def replayed_conversation(
    rows: Sequence[MessageInput],
    whispers: Sequence[StandingWhisper],
    assistant_text_type: MessageContentTypeEnum,
    replies_before: int,
) -> list[dict]:
    due = sorted(whispers, key=lambda whisper: whisper.after_rows)
    items: list[dict] = []
    for index, row in enumerate(rows):
        while due and due[0].after_rows <= index:
            items.append(context_item(f"{WHISPER_PREFIX} {due.pop(0).text}"))
        item = replayed_row(row, assistant_text_type, index < replies_before)
        if item is not None:
            items.append(item)
    items.extend(context_item(f"{WHISPER_PREFIX} {whisper.text}") for whisper in due)
    return items


def replayed_row(row: MessageInput, assistant_text_type: MessageContentTypeEnum, reply_kept: bool) -> dict | None:
    if not row.content:
        return None
    match row.speaker, row.kind:
        case SpeakerEnum.CALLER, _:
            return conversation_message(MessageRoleEnum.USER, MessageContentTypeEnum.INPUT_TEXT, row.content)
        case SpeakerEnum.ASSISTANT, _:
            return (
                conversation_message(MessageRoleEnum.ASSISTANT, assistant_text_type, row.content)
                if reply_kept
                else None
            )
        case SpeakerEnum.SYSTEM, MessageKindEnum.WHISPER:
            return context_item(f"{WHISPER_PREFIX} {row.content}")
        case _:
            return None


@dataclass(frozen=True)
class ReplyContext:
    evidence: str | None
    directive: str | None
    request: dict


def split_reply_context(command: dict) -> ReplyContext:
    response = command.get("response") or {}
    if command.get("type") != "response.create" or not {"evidence", "instructions"} & response.keys():
        return ReplyContext(None, None, command)
    kept = {key: value for key, value in response.items() if key not in ("evidence", "instructions")}
    bare = {key: value for key, value in command.items() if key != "response"}
    request = {**bare, "response": kept} if kept else bare
    return ReplyContext(response.get("evidence"), response.get("instructions"), request)


def directive_item(directive: str, item_id: str) -> dict:
    return {
        "type": "conversation.item.create",
        "item": {
            "id": item_id,
            "type": "message",
            "role": MessageRoleEnum.USER,
            "content": [{"type": MessageContentTypeEnum.INPUT_TEXT, "text": f"{WHISPER_PREFIX} {directive}"}],
        },
    }


def withdraw_directive(item_id: str) -> dict:
    return {"type": "conversation.item.delete", "item_id": item_id}


DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Продолжи разговор вслух — коротко и живой речью. Учитывай уже сказанное: короткая реплика может быть "
    "понятным ответом или просьбой повторить. Если непонятен один фрагмент, уточни только его; "
    "незаконченную мысль дай договорить, не повторяя весь вопрос. Если вопрос ясен — сразу ответь тем, "
    "что уже знаешь, без общего предложения помощи в конце. НЕ ищи в базе знаний, НЕ вызывай "
    "инструменты, НЕ пиши теги, JSON или названия инструментов. Не обещай передать вопрос менеджеру или перезвонить."
)


def dead_turn_recovery_command(native_turns: bool) -> dict:
    if native_turns:
        return {"type": "response.create"}
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": DEAD_TURN_RECOVERY_INSTRUCTIONS},
    }


ROUTE_RECOVERY_INSTRUCTIONS = (
    f"Переключения не произошло. Скажи только: «{ROUTE_UNAVAILABLE_LINE}» и жди ответа. "
    "Не отвечай на предыдущий вопрос, не называй цены, не обещай передать сообщение или перезвонить."
)


def route_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": ROUTE_RECOVERY_INSTRUCTIONS},
    }


def control_reply_command() -> dict:
    return {"type": "response.create", "response": {"tool_choice": "none"}}


ENDPOINT_UNCERTAIN_INSTRUCTIONS = (
    "Пауза достигла предела ожидания, но это не доказывает, что мысль собеседника оборвалась. "
    "Учитывай всю реплику и предыдущий разговор. На понятный законченный вопрос ответь по существу. "
    "Если мысль действительно не закончена, коротко предложи продолжить и дай договорить; "
    "не додумывай за собеседника и не отвечай на ещё не заданный вопрос."
)


def endpoint_uncertain_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "auto", "instructions": ENDPOINT_UNCERTAIN_INSTRUCTIONS},
    }


KB_DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику на его последний вопрос вслух. Сначала МОЛЧА выполни поиск по базе знаний и отвечай "
    "ТОЛЬКО найденными фактами, одним-тремя предложениями. Не проговаривай вызов инструмента, не пиши теги, "
    "JSON или названия инструментов. Никогда не начинай ответ с «Я узнал», «Я узнала», «Я нашёл», «Я нашла», «Согласно базе» — "
    "сразу называй сам факт, как будто знаешь его всегда. Если в базе знаний ничего подходящего нет — честно "
    "скажи, чего именно не знаешь. "
)


KB_DEAD_TURN_NO_MATCH_WITH_OPERATOR = (
    "Если вопрос без человека не решить и собеседник ещё не отказался от перевода, предложи соединить с оператором."
)


KB_DEAD_TURN_NO_MATCH_WITHOUT_OPERATOR = (
    "Не обещай уточнять у коллег. Предлагай другой вариант только по задаче собеседника, если он от него не отказался."
)


def kb_dead_turn_recovery_command(can_transfer_to_human: bool) -> dict:
    tail = KB_DEAD_TURN_NO_MATCH_WITH_OPERATOR if can_transfer_to_human else KB_DEAD_TURN_NO_MATCH_WITHOUT_OPERATOR
    return {
        "type": "response.create",
        "response": {"tool_choice": "auto", "instructions": KB_DEAD_TURN_RECOVERY_INSTRUCTIONS + tail},
    }


KB_GROUNDED_FACTS_HEADING = "ФАКТЫ ИЗ БАЗЫ ЗНАНИЙ:"


KB_GROUNDED_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику вслух на его последний вопрос, опираясь ТОЛЬКО на факты из базы знаний выше — они уже "
    "найдены, искать больше не нужно. Одно-три предложения, живой речью, с конкретными цифрами и "
    "названиями из этих фактов. Если фактов больше, чем помещается в три предложения, — назови главное, "
    "сохрани существенные условия и не добавляй вопрос ради продолжения разговора. "
    "Не говори, что у тебя нет информации. Не проговаривай поиск, не пиши "
    "теги, JSON или названия инструментов. Никогда не начинай ответ с «Я узнал», «Я узнала», «Я нашёл», «Я нашла», «Согласно базе» "
    "— сразу называй сам факт, как будто знаешь его всегда."
)


KB_ALREADY_HEARD_HEADING = "СОБЕСЕДНИК УЖЕ УСЛЫШАЛ ОТ ТЕБЯ:"


KB_CONTINUE_RULE = (
    "Собеседник уже услышал текст ниже — он мог оборваться на полуслове. НЕ повторяй его: продолжи "
    "с того места, где он оборвался, и договори ответ до конца. Если он уже полный — просто коротко "
    "предложи помощь дальше."
)


TOOL_RESULT_HEADING = "РЕЗУЛЬТАТ ИНСТРУМЕНТА (уже выполнен, вызывать заново не нужно):"


TOOL_GROUNDED_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику вслух на его последний вопрос, опираясь ТОЛЬКО на результат инструмента выше — "
    "он уже выполнен по-настоящему. Одно-три предложения, живой речью, с конкретными цифрами и названиями "
    "из результата. Не проговаривай вызовы, не пиши теги, JSON или названия инструментов. Не начинай с "
    "«Результат:», «По данным запроса», «Система вернула» — говори как человек, который только что "
    "посмотрел: естественно и сразу по сути."
)


def _grounded_recovery_command(instructions: str, evidence: str, already_heard: str) -> dict:
    parts = [instructions]
    if already_heard.strip():
        parts.append(f"{KB_CONTINUE_RULE}\n\n{KB_ALREADY_HEARD_HEADING}\n{already_heard.strip()}")
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "evidence": evidence, "instructions": "\n\n".join(parts)},
    }


def tool_grounded_recovery_command(result_text: str, already_heard: str) -> dict:
    return _grounded_recovery_command(
        TOOL_GROUNDED_RECOVERY_INSTRUCTIONS,
        f"{TOOL_RESULT_HEADING}\n{result_text}",
        already_heard,
    )


def kb_grounded_recovery_command(facts: str, already_heard: str) -> dict:
    return _grounded_recovery_command(
        KB_GROUNDED_RECOVERY_INSTRUCTIONS,
        f"{KB_GROUNDED_FACTS_HEADING}\n{facts}",
        already_heard,
    )


def file_search_realtime(store_id: str) -> dict:
    return {
        "type": "function",
        "name": FILE_SEARCH_TOOL_NAME,
        "description": store_id,
        "parameters": {},
        WRITES_EXTERNAL_KEY: False,
    }


RATE = 24000
CHUNK_MS = 40
RECV_POLL_S = 0.2
TRIM_THRESHOLD = 600
TRIM_KEEP_MS = 40
PLAIN_PROMPT = "Ты дружелюбный ассистент. Отвечай кратко."

Event = tuple[float, str, dict]


def server_vad(silence_ms: int) -> dict:
    return {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": silence_ms}


def production_prompt(has_knowledge_base: bool) -> str:
    return assemble_system_prompt(
        user_prompt="Ты — администратор стоматологической клиники «Практика» на Ленинском проспекте 45. "
        "Работаем ежедневно с 9:00 до 21:00. Записываем на приём, консультируем по услугам и ценам.",
        has_knowledge_base=has_knowledge_base,
        can_transfer_to_human=True,
        can_schedule_callback=True,
        voice="sofia",
        now=utcnow(),
    )


def trim_trailing_silence(pcm: bytes, thresh: int = TRIM_THRESHOLD, keep_ms: int = TRIM_KEEP_MS) -> bytes:
    a = array.array("h")
    a.frombytes(pcm)
    last = next((i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > thresh), len(a) - 1)
    return a[: min(last + int(RATE * keep_ms / 1000), len(a))].tobytes()


async def send(ws, obj) -> None:
    await ws.send(orjson.dumps(obj).decode())


async def recv_loop(ws, t0: float, events: list[Event], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=RECV_POLL_S)
        except TimeoutError:
            continue
        except websockets.ConnectionClosed as e:
            events.append((time.monotonic() - t0, f"!!CLOSED code={e.code}", {}))
            return
        ev = orjson.loads(raw)
        events.append((time.monotonic() - t0, ev.get("type", "?"), ev))


async def stream(ws, pcm: bytes) -> float:
    step = int(RATE * 2 * CHUNK_MS / 1000)
    for i in range(0, len(pcm), step):
        await send(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i : i + step]).decode()})
        await asyncio.sleep(CHUNK_MS / 1000)
    return time.monotonic()


async def open_session(silence_ms: int | None, realistic: bool = False):
    url, headers = yandex_connection_params(BASELINE_REALTIME_MODEL)
    ws = await connect_realtime_ws(url, headers)
    await send(
        ws,
        build_yandex_session_update(
            voice="sofia",
            amplua="casual",
            system_message=production_prompt(True) if realistic else PLAIN_PROMPT,
            tools=[],
            turn_detection=None if silence_ms is None else server_vad(silence_ms),
            arm_turn_detection=True,
        ),
    )
    return ws
