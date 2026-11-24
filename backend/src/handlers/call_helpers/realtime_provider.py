from dataclasses import replace

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.control import ControlOutcome
from src.ai.prompt_assembler import with_tool_capabilities
from src.enums.telephony import CallerIntentEnum, ControlAction, SideActionEnum, TranscriptScopeEnum
from src.handlers.call_helpers.cascade import CascadeHost, CascadeSession, ConversationStateEnum
from src.handlers.call_helpers.response_lifecycle import (
    ReplyRequestOrigin,
    ResponseCompletion,
    ResponseStart,
    parse_completion,
)
from src.handlers.call_helpers.tool_classification import classify_tools
from src.schemas.call import TeammateRef


class CascadeProvider:
    audio_rate = 24000
    transcript_scope = TranscriptScopeEnum.ITEM

    async def open_session(self, host: CascadeHost) -> CascadeSession:
        return CascadeSession(host)

    async def send(self, session: CascadeSession, command: dict) -> None:
        await session.send(command)

    async def send_audio(self, session: CascadeSession, pcm: bytes) -> None:
        await session.append(pcm)

    def owns_response_timeout(self, session: CascadeSession | None, response_id: str | None) -> bool:
        if session is None or session.reply is None:
            return False
        reply = session.reply
        if reply.task is None or reply.task.done():
            return False
        if not reply.started:
            return (
                session.state is ConversationStateEnum.OPEN
                and session.failure is None
                and session.host.provider_ws is session
                and not reply.cancelled
                and reply.origin == session.host._cp_reply_request_origin()
            )
        return reply.identity == response_id and session.current(reply)

    def can_adopt_current_input(self, session: CascadeSession | None, response_id: str | None) -> bool:
        if session is None or session.reply is None:
            return False
        reply = session.reply
        return (
            reply.identity == response_id
            and reply.recognized is not None
            and reply.recognized is session.recognized
            and not reply.cancelled
        )

    def has_pending_caller_input(self, session: CascadeSession) -> bool:
        return session.recognized is not None and not session.recognized.done()

    def completion(self, event: dict) -> ResponseCompletion:
        control = event.get("control")
        outcome = (
            ControlOutcome(
                ControlAction(control["action"]),
                TeammateRef.model_validate(control["target"]) if control["target"] is not None else None,
                None,
                actions=[SideActionEnum(action) for action in control["actions"]],
                failed=control.get("failed", False),
                intent=CallerIntentEnum(control["intent"]),
                fallback_model=control.get("fallback_model"),
                callback=ExtractedCallback.model_validate(control["callback"]) if control.get("callback") else None,
            )
            if control is not None
            else None
        )
        return replace(parse_completion(event), control=outcome)

    def build_session_update(
        self,
        config,
        system_message,
        tools,
    ) -> dict:
        return {
            "type": "session.update",
            "session": {
                "voice": config.voice,
                "amplua": config.amplua,
                "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
                "tools": tools,
                "assistant": {"name": config.name, "scope": config.specialty or config.description},
            },
        }

    def start(self, event: dict) -> ResponseStart:
        response = event["response"]
        origin = response["origin"]
        return ResponseStart(response["id"], ReplyRequestOrigin(origin["generation"], origin["caller_turn"]))


def get_voice_provider() -> CascadeProvider:
    return CascadeProvider()
