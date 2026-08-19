import argparse
import asyncio
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from tests.manual._summary_cases import SUMMARY_CASES, SummaryCase

from src.ai.agents.outcome_agent import INSTRUCTIONS, OutcomeDeps, outcome_agent
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum
from src.infrastructure.yandex import build_default_agent_model
from src.schemas.role_config import ROLE_CONFIGS

CONTROL_DESCRIPTION = (
    "Одно короткое предложение о том, что реально произошло в разговоре — "
    "на языке звонка, в терминах предметной области собеседника, без общих формулировок. "
    "Примеры: «Пациент записан на вторник в 15:00», "
    "«Клиент попросил перезвонить после обсуждения с супругой», "
    "«Заказ подтверждён, клиент оплатит при получении»."
)
CONTROL_PROMPT_BLOCK = (
    "2. **summary** — одно короткое естественное предложение, описывающее, что конкретно "
    "произошло, на языке звонка. Избегай общих формулировок типа «клиент проявил интерес» — "
    "будь конкретным: «Клиент записан на стрижку 20 апреля в 14:00», «Покупатель отказался "
    "из-за цены», «Назначен перезвон на завтра после обеда». Не более 280 символов."
)
TREATMENT_MARKER = "называет ДВЕ вещи"
ASSISTANT_AGENCY = ("ассистент", "напомин", "предлож", "связал", "звонил", "позвонил", "оставил сообщение", "пытал")


class ControlOutcomeResult(BaseModel):
    outcome: CallOutcomeEnum
    summary: str = Field(description=CONTROL_DESCRIPTION, min_length=5, max_length=280)
    confidence: float = Field(ge=0.0, le=1.0)


def _assistant_context(system_prompt: str) -> str:
    prompt = system_prompt.strip()
    return f"\n<инструкции_ассистента>\n{prompt}\n</инструкции_ассистента>\n" if prompt else ""


def _control_instructions() -> str:
    start = INSTRUCTIONS.index("2. **summary**")
    end = INSTRUCTIONS.index("3. **extracted_data**")
    return INSTRUCTIONS[:start] + CONTROL_PROMPT_BLOCK + "\n\n" + INSTRUCTIONS[end:]


control_agent = Agent(
    build_default_agent_model(),
    deps_type=OutcomeDeps,
    output_type=ControlOutcomeResult,
    defer_model_check=True,
)


@control_agent.instructions
def _build_control(ctx: RunContext[OutcomeDeps]) -> str:
    return _control_instructions().format(
        current_time=ctx.deps.current_time.strftime("%Y-%m-%d %H:%M:%S"),
        assistant_context=_assistant_context(ctx.deps.system_prompt),
    )


@dataclass
class Arm:
    named: int = 0
    nameable: int = 0
    invented: int = 0
    outcome_ok: int = 0
    graded: int = 0
    errors: int = 0
    over_280: int = 0
    misses: list[str] = field(default_factory=list)
    inventions: list[str] = field(default_factory=list)


def normalize(summary: str) -> str:
    return re.sub(r"(?<=\d)[\s ,](?=\d)", "", summary.lower())


def score(case: SummaryCase, summary: str, outcome: str, arm: Arm) -> None:
    said = normalize(summary)
    arm.graded += 1
    if len(summary) > 280:
        arm.over_280 += 1
    if outcome == case.expected_outcome:
        arm.outcome_ok += 1
    if case.request_stems:
        arm.nameable += 1
        if any(s in said for s in case.request_stems):
            arm.named += 1
        else:
            arm.misses.append(f"{case.name}: {summary[:130]}\n        why hard: {case.why_hard[:120]}")
    hit = [s for s in case.forbid_stems if s in said]
    if hit and not case.request_stems and any(m in said for m in ASSISTANT_AGENCY):
        hit = []
    if hit:
        arm.invented += 1
        arm.inventions.append(
            f"{case.name} [{','.join(hit)}]: {summary[:130]}\n        why hard: {case.why_hard[:120]}"
        )


async def run_arm(agent, case: SummaryCase, deps: OutcomeDeps):
    result = await agent.run(f"Классифицируй итог этого звонка:\n\n{case.transcript}", deps=deps)
    return result.output.summary, result.output.outcome.value


async def main_async(repeats: int, only: list[str], concurrency: int) -> int:
    if TREATMENT_MARKER not in INSTRUCTIONS:
        print("ERROR: outcome_agent.py does not carry the «запрос — итог» wording — nothing to A/B.")
        return 2

    cases = [c for c in SUMMARY_CASES if not only or c.name in only]
    deps = OutcomeDeps(
        current_time=datetime.now(tz=UTC),
        system_prompt=ROLE_CONFIGS[AgentRoleEnum.CUSTOM].default_prompt,
    )
    limit = asyncio.Semaphore(concurrency)
    control, treat = Arm(), Arm()

    print(f"\n{'=' * 78}\nSUMMARY A/B — {len(cases)} cases x {repeats} runs, paired same window\n{'=' * 78}")

    async def one(case: SummaryCase, agent, arm: Arm) -> None:
        async with limit:
            try:
                summary, outcome = await run_arm(agent, case, deps)
            except Exception as exc:
                arm.errors += 1
                print(f"    {case.name}: ERROR {exc}", flush=True)
                return
            score(case, summary, outcome, arm)

    jobs = []
    for case in cases:
        for _ in range(repeats):
            jobs.append(one(case, control_agent, control))
            jobs.append(one(case, outcome_agent, treat))
    await asyncio.gather(*jobs)

    for label, arm in (("CONTROL (what happened)", control), ("TREATMENT (запрос — итог)", treat)):
        named = f"{arm.named}/{arm.nameable}" if arm.nameable else "n/a"
        pct = f" ({arm.named / arm.nameable:.0%})" if arm.nameable else ""
        print(f"\n{label}")
        print(f"  request named   : {named}{pct}")
        print(f"  INVENTED        : {arm.invented}/{arm.graded}")
        print(
            f"  outcome correct : {arm.outcome_ok}/{arm.graded} ({arm.outcome_ok / arm.graded:.0%})"
            if arm.graded
            else ""
        )
        print(f"  over 280 chars  : {arm.over_280}    errors: {arm.errors}")

    print(f"\n{'=' * 78}\nTREATMENT INVENTIONS (must be zero)\n{'=' * 78}")
    for i in treat.inventions[:12]:
        print(f"  {i}")
    print(f"\n{'=' * 78}\nTREATMENT MISSES\n{'=' * 78}")
    for m in treat.misses[:12]:
        print(f"  {m}")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--concurrency", type=int, default=8)
    a = p.parse_args()
    sys.exit(asyncio.run(main_async(a.repeats, a.case, a.concurrency)))


if __name__ == "__main__":
    main()
