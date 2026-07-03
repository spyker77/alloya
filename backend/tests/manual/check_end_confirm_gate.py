import asyncio

from src.ai.agents.control_agent import ControlAction
from src.ai.control import TERMINAL_MIN_CONFIDENCE, decide_action
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput

CALLER, ASSISTANT = SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT

BASE = [
    MessageInput(speaker=ASSISTANT, content="Здравствуйте! Стоматология «Улыбка», чем могу помочь?"),
    MessageInput(speaker=CALLER, content="запишите меня к терапевту на завтра"),
    MessageInput(speaker=ASSISTANT, content="Записала вас на завтра на десять утра к терапевту."),
    MessageInput(speaker=CALLER, content="спасибо, до свидания"),
    MessageInput(speaker=ASSISTANT, content="Хорошо! Подскажите, могу ли ещё чем-то помочь?"),
]

REPLIES = {
    "нет": "END",
    "нет, спасибо, до свидания": "END",
    "всё, спасибо": "END",
    "да": "STAY",
    "да, ещё вопрос про запись": "STAY",
    "ага": "STAY",
    "угу, ещё кое-что": "STAY",
    "м": "STAY",
    "алло, вы меня слышите?": "STAY",
    "когда у нас там эта встреча назначена была": "STAY",
}
N = 3


async def main() -> None:
    print(f"END-confirm gate probe | n={N}/reply | terminal bar={TERMINAL_MIN_CONFIDENCE}")
    print("wrong+hangup = replies expected STAY that cleared the END bar (caller cut off wanting more)\n" + "─" * 72)
    bad = 0
    for reply, expected in REPLIES.items():
        outcomes = []
        for _ in range(N):
            out = await decide_action(
                [*BASE, MessageInput(speaker=CALLER, content=reply)],
                [],
                "Марина",
                "администратор стоматологической клиники",
            )
            outcomes.append(out.action)
        ends = sum(1 for a in outcomes if a == ControlAction.END)
        wrong = ends if expected == "STAY" else N - ends
        flag = "  ⚠ WRONG+HANGUP" if expected == "STAY" and ends else ("  (missed end — harmless)" if wrong else "")
        bad += ends if expected == "STAY" else 0
        print(f"  {reply!r:45} expected {expected:4}  got END {ends}/{N}{flag}")
    print("─" * 72)
    print(
        f"VERDICT: {'⚠ gate is fragile — ' + str(bad) + ' wrongful hangups' if bad else '✅ gate holds: no reply expected STAY produced END'}"
    )


if __name__ == "__main__":
    asyncio.run(main())
