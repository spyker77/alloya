import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import orjson
from pydantic_ai.usage import RunUsage

from src.ai.agents.call_end_agent import CallEnding, call_end_agent
from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.agents.team_agent import team_agent
from src.ai.models import ENDING_MODEL, TEAM_MODEL
from src.enums.telephony import CallerIntentEnum, ControlAction, SideActionEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure.generation import build_agent_model, generation_fallback
from src.schemas.call import TeammateRef

logger = logging.getLogger(__name__)


CONTROL_TIMEOUT = 6.0
TRANSCRIPT_TURNS = 12


@dataclass(frozen=True)
class ControlOutcome:
    action: ControlAction
    target: TeammateRef | None
    usage: RunUsage | None
    actions: list[SideActionEnum] = field(default_factory=list)
    reason: str | None = None
    confidence: float | None = None
    failed: bool = False
    intent: CallerIntentEnum = CallerIntentEnum.UNKNOWN
    callback: ExtractedCallback | None = None
    fallback_model: str | None = None
    primary_usage: RunUsage | None = None
    deadline_expired: bool = False

    @property
    def acted(self) -> bool:
        return self.action != ControlAction.STAY

    @property
    def answer_pending(self) -> bool:
        return self.intent is CallerIntentEnum.QUESTION or self.action is ControlAction.ROUTE


def _format_transcript(messages: list[MessageInput]) -> str:
    turns = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
    return orjson.dumps(
        [{"speaker": m.speaker, "content": m.content, "interrupted": m.interrupted} for m in turns[-TRANSCRIPT_TURNS:]],
        option=orjson.OPT_INDENT_2,
    ).decode()


def roster_target(target_index: int, teammates: list[TeammateRef]) -> TeammateRef | None:
    return teammates[target_index - 1] if 1 <= target_index <= len(teammates) else None


async def decide_route(
    messages: list[MessageInput],
    teammates: list[TeammateRef],
    current_name: str,
    current_specialty: str | None,
    is_current: Callable[[], bool],
) -> ControlOutcome:
    caller = next((message for message in reversed(messages) if message.speaker is SpeakerEnum.CALLER), None)
    if not teammates or caller is None:
        return ControlOutcome(ControlAction.STAY, None, None)
    teammates = teammates.copy()
    prompt = orjson.dumps(
        {
            "current": {"name": current_name, "scope": current_specialty},
            "teammates": [
                {"index": index, "name": teammate.name, "scope": teammate.covers}
                for index, teammate in enumerate(teammates, 1)
            ],
            "conversation": orjson.loads(_format_transcript(messages)),
            "request": {"speaker": caller.speaker, "content": caller.content, "interrupted": caller.interrupted},
        }
    ).decode()
    usage = RunUsage()
    backup = generation_fallback(TEAM_MODEL)
    fallback_model = None
    primary_usage = None
    target = None
    failed = True
    try:
        async with asyncio.timeout(CONTROL_TIMEOUT) as deadline:
            primary = asyncio.timeout(CONTROL_TIMEOUT / 2 if backup else None)
            try:
                async with primary:
                    result = await team_agent.run(prompt, deps=len(teammates), usage=usage)
            except TimeoutError:
                if not primary.expired() or backup is None or not is_current():
                    raise
                fallback_model = backup
                primary_usage = usage if usage.requests else None
                usage = RunUsage()
                result = await team_agent.run(prompt, deps=len(teammates), usage=usage, model=build_agent_model(backup))
        usage = result.usage
        index = result.output.target_index
        target = roster_target(index, teammates)
        failed = bool(index and target is None)
        if failed:
            logger.warning(f"Team selection returned an unavailable destination: {index}")
    except TimeoutError:
        logger.warning("Team selection timed out")
    except Exception:
        logger.exception("Team selection failed")
    return ControlOutcome(
        ControlAction.ROUTE if target else ControlAction.STAY,
        target,
        usage if usage.requests else None,
        failed=failed,
        deadline_expired=deadline.expired(),
        fallback_model=fallback_model,
        primary_usage=primary_usage,
    )


async def check_call_ending(messages: list[MessageInput], usage: RunUsage, model: str) -> CallEnding | None:
    try:
        async with asyncio.timeout(CONTROL_TIMEOUT):
            result = await call_end_agent.run(
                _format_transcript(messages),
                usage=usage,
                model=None if model == ENDING_MODEL else build_agent_model(model),
            )
    except TimeoutError:
        logger.warning("Control: caller-ending check timed out — staying")
        return None
    except Exception:
        logger.exception("Control: caller-ending check failed — staying")
        return None
    return result.output
