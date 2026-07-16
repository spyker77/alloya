import asyncio
import logging
import time
from dataclasses import dataclass, field

from pydantic_ai.usage import RunUsage

from src.ai.agents.control_agent import ControlAction, SideActionEnum, control_agent
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef

logger = logging.getLogger(__name__)

CONTROL_TIMEOUT = 6.0
TRANSCRIPT_TURNS = 12  # only the recent tail matters for the latest request
# END/ESCALATE are higher-stakes than routing (hanging up / pulling in a human), so demand more confidence.
ROUTE_MIN_CONFIDENCE = 0.6
TERMINAL_MIN_CONFIDENCE = 0.75
IRREVERSIBLE_SIDE_ACTIONS = frozenset({SideActionEnum.SEND_EMAIL})


@dataclass(frozen=True)
class ControlOutcome:
    action: ControlAction
    target: TeammateRef | None
    usage: RunUsage | None
    actions: list[SideActionEnum] = field(default_factory=list)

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


def _stay(usage: RunUsage | None, actions: list[SideActionEnum] | None = None) -> ControlOutcome:
    return ControlOutcome(action=ControlAction.STAY, target=None, usage=usage, actions=actions or [])


def _last_caller(messages: list[MessageInput]) -> str:
    return next((m.content for m in reversed(messages) if m.speaker == SpeakerEnum.CALLER), "")


def _gate_side_actions(actions: list[SideActionEnum], confidence: float) -> list[SideActionEnum]:
    if confidence >= TERMINAL_MIN_CONFIDENCE:
        return actions
    return [a for a in actions if a not in IRREVERSIBLE_SIDE_ACTIONS]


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

    roster = (
        "\n".join(f"{i}. {t.name}: {t.description or '—'}" for i, t in enumerate(teammates, 1))
        or "(нет других специалистов)"
    )
    prompt = (
        f"Текущий ассистент: {current_name} — {current_description or '—'}\n\n"
        f"Специалисты команды (для перевода выбирай НОМЕРОМ):\n{roster}\n\n"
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
    decision = result.output
    actions = _gate_side_actions(decision.actions, decision.confidence)

    if decision.action == ControlAction.ROUTE:
        if decision.confidence < ROUTE_MIN_CONFIDENCE:
            return _stay(result.usage, actions)
        idx = decision.target_index
        if not 1 <= idx <= len(teammates):  # fail-closed: 0 = no target, or a hallucinated out-of-range number
            logger.info(
                f"Control: route to out-of-range #{idx} (roster={len(teammates)}) — staying ({elapsed_ms:.0f}ms)"
            )
            return _stay(result.usage, actions)
        match = teammates[idx - 1]
        logger.info(
            f"Control → ROUTE {match.name} (#{idx}, conf={decision.confidence:.2f}, {elapsed_ms:.0f}ms) {decision.reason}"
        )
        return ControlOutcome(action=ControlAction.ROUTE, target=match, usage=result.usage, actions=actions)

    if decision.action in (ControlAction.END, ControlAction.ESCALATE):
        if decision.confidence < TERMINAL_MIN_CONFIDENCE:
            return _stay(result.usage, actions)
        last = _last_caller(convo)
        logger.info(
            f"Control → {decision.action.value.upper()} (conf={decision.confidence:.2f}, {elapsed_ms:.0f}ms) "
            f"last={last[:80]!r} reason={decision.reason}"
        )
        return ControlOutcome(action=decision.action, target=None, usage=result.usage, actions=actions)

    return _stay(result.usage, actions)
