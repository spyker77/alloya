import base64
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, Protocol

import orjson

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction, SideActionEnum
from src.ai.control import ControlOutcome
from src.ai.models import MODEL_REGISTRY, ModelProviderEnum
from src.ai.prompt_assembler import with_tool_capabilities
from src.config import CONFIG
from src.enums.assistant import OpenAIVoiceEnum, VadEngineEnum, VoiceEngineEnum, YandexVoiceEnum
from src.enums.telephony import MessageContentTypeEnum, TranscriptScopeEnum
from src.handlers.call_helpers.cascade import CascadeSession
from src.handlers.call_helpers.constants import build_vad_config
from src.handlers.call_helpers.provider import ReplyContext, split_reply_context
from src.handlers.call_helpers.response_lifecycle import (
    ReplyRequestOrigin,
    ResponseCompletion,
    ResponseStart,
    parse_completion,
    parse_start,
)
from src.handlers.call_helpers.session import build_openai_session_update, build_yandex_session_update, wire_tools
from src.handlers.call_helpers.tool_classification import classify_tools
from src.infrastructure.yandex import YANDEX_DATA_LOGGING_OFF, yandex_model_uri
from src.schemas.call import TeammateRef

logger = logging.getLogger(__name__)

SessionConnector = Callable[[str, dict], Awaitable[Any]]

YANDEX_TO_OPENAI_VOICE = {
    YandexVoiceEnum.SOFIA: OpenAIVoiceEnum.SHIMMER,
    YandexVoiceEnum.VERA: OpenAIVoiceEnum.CORAL,
    YandexVoiceEnum.VASILY: OpenAIVoiceEnum.ECHO,
    YandexVoiceEnum.SERGEY: OpenAIVoiceEnum.ASH,
    YandexVoiceEnum.DENIS: OpenAIVoiceEnum.CEDAR,
    YandexVoiceEnum.IRINA: OpenAIVoiceEnum.SAGE,
}


def resolve_turn_detection(engine: VadEngineEnum) -> dict | None:
    return None if engine is VadEngineEnum.MANUAL else build_vad_config()


class RealtimeProvider(Protocol):
    audio_rate: int
    assistant_text_type: MessageContentTypeEnum
    cached_tokens_inclusive: bool
    meters_audio_seconds: bool
    speaks_pcm: bool
    transcript_scope: TranscriptScopeEnum
    coalesces_reply_requests: bool
    keeps_conversation: bool
    continues_turns: bool
    answers_off_band: bool
    native_turns: bool
    spaces_reply_requests: bool

    async def open_session(self, host: Any, connect: SessionConnector) -> Any: ...
    async def send(self, session: Any, command: dict) -> None: ...
    async def send_audio(self, session: Any, pcm: bytes) -> None: ...
    def owns_response_timeout(self, session: Any, response_id: str | None) -> bool: ...
    def reply_context(self, command: dict) -> ReplyContext: ...
    def turn_detection(self, engine: VadEngineEnum) -> dict | None: ...
    def start(self, event: dict) -> ResponseStart: ...
    def completion(self, event: dict) -> ResponseCompletion: ...
    def voice(self, configured: str) -> str: ...
    def build_session_update(
        self,
        config: Any,
        system_message: str,
        tools: list[dict],
        turn_detection: dict | None,
        arm_turn_detection: bool,
        audio_format: dict,
    ) -> dict: ...


class YandexRealtimeProvider:
    audio_rate = 24000
    assistant_text_type = MessageContentTypeEnum.INPUT_TEXT
    cached_tokens_inclusive = False
    meters_audio_seconds = True
    speaks_pcm = True
    transcript_scope = TranscriptScopeEnum.CUMULATIVE
    coalesces_reply_requests = True
    keeps_conversation = True
    continues_turns = True
    answers_off_band = True
    native_turns = False
    spaces_reply_requests = True

    async def open_session(self, host: Any, connect: SessionConnector) -> Any:
        return await connect(*self.connection_params(CONFIG.REALTIME_MODEL))

    async def send(self, session: Any, command: dict) -> None:
        await session.send(orjson.dumps(command).decode())

    async def send_audio(self, session: Any, pcm: bytes) -> None:
        await self.send(session, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()})

    def reply_context(self, command: dict) -> ReplyContext:
        return split_reply_context(command)

    def owns_response_timeout(self, session: Any, response_id: str | None) -> bool:
        return False

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        url = f"{CONFIG.YANDEX_REALTIME_BASE_URL.rstrip('/')}/v1/realtime?model={yandex_model_uri(llm_model)}"
        return url, {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}", **YANDEX_DATA_LOGGING_OFF}

    def start(self, event: dict) -> ResponseStart:
        return parse_start(event)

    def completion(self, event: dict) -> ResponseCompletion:
        return parse_completion(event)

    def turn_detection(self, engine: VadEngineEnum) -> dict | None:
        return resolve_turn_detection(engine)

    def voice(self, configured: str) -> str:
        return configured

    def build_session_update(
        self,
        config,
        system_message,
        tools,
        turn_detection,
        arm_turn_detection,
        audio_format,
    ) -> dict:
        return build_yandex_session_update(
            voice=config.voice,
            amplua=config.amplua,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
        )


class OpenAIRealtimeProvider:
    audio_rate = 24000
    assistant_text_type = MessageContentTypeEnum.OUTPUT_TEXT
    cached_tokens_inclusive = True
    meters_audio_seconds = False
    speaks_pcm = False
    transcript_scope = TranscriptScopeEnum.ITEM
    coalesces_reply_requests = False
    keeps_conversation = True
    continues_turns = True
    answers_off_band = True
    native_turns = False
    spaces_reply_requests = True

    async def open_session(self, host: Any, connect: SessionConnector) -> Any:
        return await connect(*self.connection_params(CONFIG.REALTIME_MODEL))

    async def send(self, session: Any, command: dict) -> None:
        await session.send(orjson.dumps(command).decode())

    async def send_audio(self, session: Any, pcm: bytes) -> None:
        await self.send(session, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()})

    def reply_context(self, command: dict) -> ReplyContext:
        return split_reply_context(command)

    def owns_response_timeout(self, session: Any, response_id: str | None) -> bool:
        return False

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        url = f"wss://api.openai.com/v1/realtime?model={llm_model}"
        return url, {"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"}

    def start(self, event: dict) -> ResponseStart:
        return parse_start(event)

    def completion(self, event: dict) -> ResponseCompletion:
        return parse_completion(event)

    def turn_detection(self, engine: VadEngineEnum) -> dict | None:
        return resolve_turn_detection(engine)

    def voice(self, configured: str) -> str:
        if configured in set(OpenAIVoiceEnum):
            return configured
        return YANDEX_TO_OPENAI_VOICE.get(YandexVoiceEnum(configured), OpenAIVoiceEnum.SHIMMER).value

    def build_session_update(
        self,
        config,
        system_message,
        tools,
        turn_detection,
        arm_turn_detection,
        audio_format,
    ) -> dict:
        return build_openai_session_update(
            model=CONFIG.REALTIME_MODEL,
            voice=self.voice(config.voice),
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
            audio_format=audio_format,
        )


class CascadeProvider:
    audio_rate = 24000
    assistant_text_type = MessageContentTypeEnum.INPUT_TEXT
    cached_tokens_inclusive = False
    speaks_pcm = True
    transcript_scope = TranscriptScopeEnum.ITEM
    meters_audio_seconds = False
    coalesces_reply_requests = False
    keeps_conversation = False
    continues_turns = False
    answers_off_band = False
    native_turns = True
    spaces_reply_requests = False

    async def open_session(self, host: Any, connect: SessionConnector) -> CascadeSession:
        return CascadeSession(host)

    async def send(self, session: CascadeSession, command: dict) -> None:
        await session.send(command)

    async def send_audio(self, session: CascadeSession, pcm: bytes) -> None:
        await session.append(pcm)

    def reply_context(self, command: dict) -> ReplyContext:
        return ReplyContext(None, None, command)

    def owns_response_timeout(self, session: CascadeSession | None, response_id: str | None) -> bool:
        if session is None or session.reply is None:
            return False
        reply = session.reply
        return (
            reply.identity == response_id
            and reply.task is not None
            and not reply.task.done()
            and session.current(reply)
        )

    def completion(self, event: dict) -> ResponseCompletion:
        control = event.get("control")
        outcome = (
            ControlOutcome(
                ControlAction(control["action"]),
                TeammateRef.model_validate(control["target"]) if control["target"] is not None else None,
                None,
                actions=[SideActionEnum(action) for action in control["actions"]],
                intent=CallerIntentEnum(control["intent"]),
            )
            if control is not None
            else None
        )
        return replace(parse_completion(event), control=outcome)

    def voice(self, configured: str) -> str:
        return configured

    def build_session_update(
        self,
        config,
        system_message,
        tools,
        turn_detection,
        arm_turn_detection,
        audio_format,
    ) -> dict:
        return {
            "type": "session.update",
            "session": {
                "voice": config.voice,
                "amplua": config.amplua,
                "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
                "tools": wire_tools(tools),
                "assistant": {"name": config.name, "scope": config.specialty or config.description},
            },
        }

    def turn_detection(self, engine: VadEngineEnum) -> None:
        if engine is not VadEngineEnum.MANUAL:
            raise RuntimeError("Cascade requires media-leg caller voice events")

    def start(self, event: dict) -> ResponseStart:
        response = event["response"]
        origin = response["origin"]
        return ResponseStart(response["id"], ReplyRequestOrigin(origin["generation"], origin["caller_turn"]))


def get_voice_provider(vad_engine: VadEngineEnum) -> RealtimeProvider:
    match CONFIG.VOICE_ENGINE:
        case VoiceEngineEnum.REALTIME:
            return get_realtime_provider(CONFIG.REALTIME_MODEL)
        case VoiceEngineEnum.CASCADE:
            provider = CascadeProvider()
            provider.turn_detection(vad_engine)
            return provider
        case _:
            raise ValueError(CONFIG.VOICE_ENGINE)


def get_realtime_provider(llm_model: str) -> YandexRealtimeProvider | OpenAIRealtimeProvider:
    spec = MODEL_REGISTRY.get(llm_model)
    if spec is None:
        raise KeyError(f"Unknown realtime model '{llm_model}'. Known: {sorted(MODEL_REGISTRY)}")
    if spec.provider is ModelProviderEnum.YANDEX:
        return YandexRealtimeProvider()
    return OpenAIRealtimeProvider()
