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
# A scheduled callback spends real minutes dialling a real person who may never have asked. Reversibility,
# not action type, sets the tier — so it sits with the terminal actions, not with STAY.
SIDE_ACTION_MIN_CONFIDENCE = 0.75


@dataclass(frozen=True)
class ControlOutcome:
    action: ControlAction
    target: TeammateRef | None
    usage: RunUsage | None
    actions: list[SideActionEnum] = field(default_factory=list)
    reason: str | None = None
    confidence: float | None = None
    dtmf_digits: str = ""

    @property
    def acted(self) -> bool:
        return self.action != ControlAction.STAY


def _roster_line(index: int, name: str, specialty: str | None) -> str:
    return f"{index}. {name}: {specialty or '—'}"


def _format_transcript(messages: list[MessageInput]) -> str:
    turns = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
    return "\n".join(
        f"{'Собеседник' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {m.content}"
        for m in turns[-TRANSCRIPT_TURNS:]
    )


def _stay(usage: RunUsage | None, actions: list[SideActionEnum] | None = None, dtmf_digits: str = "") -> ControlOutcome:
    return ControlOutcome(
        action=ControlAction.STAY,
        target=None,
        usage=usage,
        actions=actions or [],
        dtmf_digits=dtmf_digits,
    )


def _last_caller(messages: list[MessageInput]) -> str:
    return next((m.content for m in reversed(messages) if m.speaker == SpeakerEnum.CALLER), "")


ANNOUNCED_HANDOFF_CAUTION = (
    "ВНИМАНИЕ: ассистент в последней реплике объявил перевод. Объявление — НЕ решение и НЕ основание. "
    "Подтверди перевод, только если ПОСЛЕДНИЙ запрос собеседника сам по себе явно относится к зоне другого "
    "специалиста. Общие вопросы (график работы, адрес, куда дозвонился) ведёт текущий ассистент — тогда "
    "выбирай stay, даже если ассистент пообещал перевод или сказал, что не знает ответа."
)


async def decide_action(
    messages: list[MessageInput],
    teammates: list[TeammateRef],
    current_name: str,
    current_specialty: str | None,
    announced_handoff: bool,
) -> ControlOutcome:
    """Unified control-plane decision for the latest caller turn: stay / route / end / escalate.

    Replaces the realtime model's control-flow tools (transfer_to_assistant / end_call / transfer_to_human).
    Guardrailed and safe-by-default: anything uncertain or unresolvable degrades to STAY. `current_*` lets the
    router recognise a request already in the active assistant's zone (avoids post-handoff ping-pong)."""
    convo = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
    if not any(m.speaker == SpeakerEnum.CALLER for m in convo):
        return _stay(None)

    roster = "\n".join(
        [_roster_line(0, f"{current_name} (сейчас ведёт разговор)", current_specialty)]
        + [_roster_line(i, t.name, t.specialty) for i, t in enumerate(teammates, 1)]
    )
    caution = f"{ANNOUNCED_HANDOFF_CAUTION}\n\n" if announced_handoff else ""
    prompt = (
        f"Кто должен вести ПОСЛЕДНИЙ запрос собеседника? Выбери НОМЕРОМ из списка:\n{roster}\n\n"
        f"Разговор:\n{_format_transcript(convo)}\n\n{caution}"
        "Если запрос в зоне текущего ассистента (номер 0) — это «stay». "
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
    actions = decision.actions
    dtmf_digits = decision.dtmf_digits if SideActionEnum.SEND_DTMF in actions else ""
    if actions and decision.confidence < SIDE_ACTION_MIN_CONFIDENCE:
        logger.info(
            f"Control: dropping side actions {[a.value for a in actions]} "
            f"at conf={decision.confidence:.2f} < {SIDE_ACTION_MIN_CONFIDENCE}"
        )
        actions = []
        dtmf_digits = ""

    if decision.action == ControlAction.ROUTE:
        if decision.confidence < ROUTE_MIN_CONFIDENCE:
            return _stay(result.usage, actions, dtmf_digits)
        idx = decision.target_index
        if not 1 <= idx <= len(teammates):  # fail-closed: 0 = no target, or a hallucinated out-of-range number
            logger.info(
                f"Control: route to out-of-range #{idx} (roster={len(teammates)}) — staying ({elapsed_ms:.0f}ms)"
            )
            return _stay(result.usage, actions, dtmf_digits)
        match = teammates[idx - 1]
        logger.info(
            f"Control → ROUTE {match.name} (#{idx}, conf={decision.confidence:.2f}, {elapsed_ms:.0f}ms) {decision.reason}"
        )
        return ControlOutcome(
            action=ControlAction.ROUTE,
            target=match,
            usage=result.usage,
            actions=actions,
            reason=decision.reason,
            confidence=decision.confidence,
            dtmf_digits=dtmf_digits,
        )

    if decision.action in (ControlAction.END, ControlAction.ESCALATE):
        if decision.confidence < TERMINAL_MIN_CONFIDENCE:
            return _stay(result.usage, actions, dtmf_digits)
        last = _last_caller(convo)
        logger.info(
            f"Control → {decision.action.value.upper()} (conf={decision.confidence:.2f}, {elapsed_ms:.0f}ms) "
            f"last={last[:80]!r} reason={decision.reason}"
        )
        return ControlOutcome(
            action=decision.action,
            target=None,
            usage=result.usage,
            actions=actions,
            dtmf_digits=dtmf_digits,
        )

    return _stay(result.usage, actions, dtmf_digits)
