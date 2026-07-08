import asyncio
import logging
import time
from dataclasses import dataclass

from pydantic_ai.usage import RunUsage

from src.ai.agents.control_agent import ControlAction, control_agent
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef

logger = logging.getLogger(__name__)

CONTROL_TIMEOUT = 6.0
TRANSCRIPT_TURNS = 12  # only the recent tail matters for the latest request
# END/ESCALATE are higher-stakes than routing (hanging up / pulling in a human), so demand more confidence.
ROUTE_MIN_CONFIDENCE = 0.6
TERMINAL_MIN_CONFIDENCE = 0.75


@dataclass(frozen=True)
class ControlOutcome:
    action: ControlAction
    target: TeammateRef | None
    usage: RunUsage | None

    @property
    def acted(self) -> bool:
        return self.action != ControlAction.STAY


def _format_transcript(messages: list[MessageInput]) -> str:
    lines: list[str] = []
    for m in messages[-TRANSCRIPT_TURNS:]:
        if m.speaker == SpeakerEnum.CALLER:
            lines.append(f"Собеседник: {m.content}")
        elif m.speaker == SpeakerEnum.ASSISTANT:
            lines.append(f"Ассистент: {m.content}")
    return "\n".join(lines)


def _match_teammate(target: str, teammates: list[TeammateRef]) -> TeammateRef | None:
    name = target.strip()
    exact = next((t for t in teammates if t.name == name), None)
    if exact:
        return exact
    folded = name.casefold()
    return next((t for t in teammates if t.name.casefold() == folded), None)


def _stay(usage: RunUsage | None) -> ControlOutcome:
    return ControlOutcome(action=ControlAction.STAY, target=None, usage=usage)


def _last_caller(messages: list[MessageInput]) -> str:
    return next((m.content for m in reversed(messages) if m.speaker == SpeakerEnum.CALLER), "")


async def decide_action(
    messages: list[MessageInput],
    teammates: list[TeammateRef],
    current_name: str,
    current_description: str | None = None,
) -> ControlOutcome:
    """Unified control-plane decision for the latest caller turn: stay / route / end / escalate.

    Replaces the realtime model's control-flow tools (transfer_to_assistant / end_call / transfer_to_human).
    Guardrailed and safe-by-default: anything uncertain or unresolvable degrades to STAY. `current_*` lets the
    router recognise a request already in the active assistant's zone (avoids post-handoff ping-pong)."""
    convo = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
    if not any(m.speaker == SpeakerEnum.CALLER for m in convo):
        return _stay(None)

    roster = "\n".join(f"- {t.name}: {t.description or '—'}" for t in teammates) or "(нет других специалистов)"
    prompt = (
        f"Текущий ассистент: {current_name} — {current_description or '—'}\n\n"
        f"Другие специалисты команды:\n{roster}\n\n"
        f"Разговор:\n{_format_transcript(convo)}\n\n"
        "Что сделать с ПОСЛЕДНИМ запросом собеседника?"
    )
    started = time.monotonic()
    try:
        async with asyncio.timeout(CONTROL_TIMEOUT):
            result = await control_agent.run(prompt)
    except TimeoutError:
        logger.warning(f"Control supervisor timed out after {CONTROL_TIMEOUT}s — staying")
        return _stay(None)
    except Exception:
        logger.exception("Control supervisor failed — staying")
        return _stay(None)
    elapsed_ms = (time.monotonic() - started) * 1000
    d = result.output

    if d.action == ControlAction.ROUTE:
        if d.confidence < ROUTE_MIN_CONFIDENCE:
            return _stay(result.usage)
        match = _match_teammate(d.target, teammates)
        if match is None:
            logger.info(f"Control: route to unknown target {d.target!r} — staying ({elapsed_ms:.0f}ms)")
            return _stay(result.usage)
        logger.info(f"Control → ROUTE {match.name} (conf={d.confidence:.2f}, {elapsed_ms:.0f}ms) {d.reason}")
        return ControlOutcome(action=ControlAction.ROUTE, target=match, usage=result.usage)

    if d.action in (ControlAction.END, ControlAction.ESCALATE):
        if d.confidence < TERMINAL_MIN_CONFIDENCE:
            return _stay(result.usage)
        last = _last_caller(convo)
        logger.info(
            f"Control → {d.action.value.upper()} (conf={d.confidence:.2f}, {elapsed_ms:.0f}ms) "
            f"last={last[:80]!r} reason={d.reason}"
        )
        return ControlOutcome(action=d.action, target=None, usage=result.usage)

    return _stay(result.usage)
