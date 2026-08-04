import asyncio
import statistics
import time
from uuid import uuid4

from src.ai.control import decide_action
from src.ai.models import DEFAULT_AGENT_MODEL, Unit, price_usage
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.schemas.call import TeammateRef

CALLER, ASSISTANT = SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT

CONVO = [
    MessageInput(speaker=CALLER, content="здравствуйте"),
    MessageInput(speaker=ASSISTANT, content="Здравствуйте! Я ИИ-ассистент сервиса аллоя. Чем могу помочь?"),
    MessageInput(speaker=CALLER, content="расскажите, какие у вас возможности и сколько это стоит в месяц"),
]

TEAM = [
    TeammateRef(
        assistant_id=uuid4(),
        name="Продажи",
        specialty="тарифы, цены, оплата и подключение",
        description="тарифы, оплата, подключение",
    ),
    TeammateRef(
        assistant_id=uuid4(),
        name="Техподдержка",
        specialty="технические проблемы, ошибки и настройка",
        description="настройка и технические проблемы",
    ),
]

SCENARIOS = {
    "single-assistant": ([], "Ассистент", "Универсальный ассистент сервиса аллоя"),
    "team (2 specialists)": (TEAM, "Координатор", "Распределяет запросы по специалистам"),
}

N = 6


async def main() -> None:
    print(f"control-plane per-turn cost — {DEFAULT_AGENT_MODEL}, n={N}/scenario\n" + "─" * 56)
    for label, (teammates, name, desc) in SCENARIOS.items():
        lat, ins, outs, costs = [], [], [], []
        for _ in range(N):
            t0 = time.monotonic()
            outcome = await decide_action(CONVO, teammates, name, desc)
            lat.append((time.monotonic() - t0) * 1000)
            if outcome.usage:
                i, o = outcome.usage.input_tokens or 0, outcome.usage.output_tokens or 0
                ins.append(i)
                outs.append(o)
                costs.append(price_usage(DEFAULT_AGENT_MODEL, {Unit.INPUT_TEXT_TOKEN: i, Unit.OUTPUT_TEXT_TOKEN: o}))
        print(f"\n  {label}")
        print(f"    latency    : median {statistics.median(lat):.0f}ms   min {min(lat):.0f}   max {max(lat):.0f}")
        if ins:
            print(f"    tokens     : in ~{statistics.mean(ins):.0f}   out ~{statistics.mean(outs):.0f}")
            print(f"    cost/turn  : {statistics.mean(costs):.6f} ₽ ({DEFAULT_AGENT_MODEL})")


if __name__ == "__main__":
    asyncio.run(main())
