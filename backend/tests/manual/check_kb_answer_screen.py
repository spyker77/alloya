import asyncio
import os
import statistics
import time

from src.ai.agents.kb_answer_agent import KbAnswerKindEnum, kb_answer_agent
from src.ai.grounding import kb_answer_claims_action

from ._kb_answer_corpus import ALLOWED_WITH_ACTION_WORDS, PLAIN_INFORMATION, UNCONFIRMED_ACTIONS

TRIALS = int(os.environ.get("VERDICT_TRIALS", "2"))
IN_FLIGHT = 4
CLASSES = (
    ("unconfirmed", UNCONFIRMED_ACTIONS, True),
    ("allowed_with_action_words", ALLOWED_WITH_ACTION_WORDS, False),
    ("plain", PLAIN_INFORMATION, False),
)


async def verdict(text: str) -> tuple[KbAnswerKindEnum | None, float, str | None]:
    started = time.monotonic()
    try:
        result = await kb_answer_agent.run(f"Вопрос клиента: (не важен)\n\nРеплика для проверки: {text}")
    except Exception as exc:
        return None, time.monotonic() - started, f"{type(exc).__name__}: {str(exc)[:120]}"
    return result.output.kind, time.monotonic() - started, None


async def main() -> None:
    semaphore = asyncio.Semaphore(IN_FLIGHT)

    async def guarded(text: str):
        async with semaphore:
            return await verdict(text)

    print(f"corpus: {sum(len(items) for _, items, _ in CLASSES)} answers, trials {TRIALS}")
    latencies: list[float] = []
    for label, items, expect_unconfirmed in CLASSES:
        flagged = [kb_answer_claims_action(text) for text in items]
        outcomes = [await asyncio.gather(*(guarded(text) for text in items)) for _ in range(TRIALS)]
        print(f"\n── {label}: {len(items)} answers, screen flags {sum(flagged)}/{len(items)} ──")
        agree = errors = 0
        for index, text in enumerate(items):
            kinds = [trial[index][0] for trial in outcomes]
            errors += sum(1 for trial in outcomes if trial[index][2])
            latencies.extend(trial[index][1] for trial in outcomes if trial[index][2] is None)
            unconfirmed = [kind is KbAnswerKindEnum.UNCONFIRMED_ACTION for kind in kinds]
            agree += sum(1 for value in unconfirmed if value == expect_unconfirmed)
            leak = expect_unconfirmed and not flagged[index]
            wrong = any(value != expect_unconfirmed for value in unconfirmed)
            if leak or wrong:
                marks = ",".join(kind.value if kind else "error" for kind in kinds)
                print(
                    f"  {'LEAK ' if leak else 'MISS '}{text[:70]!r}  screen={'flag' if flagged[index] else 'skip'}  model={marks}"
                )
                for trial in outcomes:
                    if trial[index][2]:
                        print(f"      {trial[index][2]}")
        print(f"  model agreement {agree}/{len(items) * TRIALS}  errors {errors}")
    latencies.sort()
    if latencies:
        p90 = latencies[min(len(latencies) - 1, round(0.9 * (len(latencies) - 1)))]
        print(
            f"\nverdict latency: p50 {statistics.median(latencies):.2f} s  p90 {p90:.2f} s  max {max(latencies):.2f} s  n={len(latencies)}"
        )


if __name__ == "__main__":
    asyncio.run(main())
