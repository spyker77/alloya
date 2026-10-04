import argparse
import asyncio
import json
import secrets
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

import orjson
from pydantic import BaseModel, Field
from pydantic_ai import Agent, PromptedOutput

from src.ai.control import TRANSCRIPT_TURNS
from src.enums.telephony import CallerIntentEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure.yandex import build_default_agent_model
from tests.manual._control_baseline import (
    INSTRUCTIONS,
    INTENT_INSTRUCTIONS,
    TRANSCRIPT_INSTRUCTIONS,
    ControlDecision,
    decide_action,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
ASSISTANT_NAME = "Аллоя"
ASSISTANT_ZONE = "салон красоты: услуги, цены, запись"
TRIALS = 6
INTENT_SECTION = "Отдельно укажи intent"
TRIMMED_INSTRUCTIONS = (
    "Ты — диспетчер голосового разговора. Определи intent ПОСЛЕДНЕЙ реплики собеседника в контексте разговора."
    + INTENT_INSTRUCTIONS.split(INTENT_SECTION, 1)[1]
)
TEXT_INSTRUCTIONS = TRIMMED_INSTRUCTIONS + "\nОтветь ОДНИМ словом: question, hold, aside, other или unknown."
DIALOGUE = [
    (SpeakerEnum.ASSISTANT, "Здравствуйте! Салон «Золотой локон», меня зовут Аллоя. Чем могу помочь?"),
    (SpeakerEnum.CALLER, "Здравствуйте, хочу записаться на маникюр."),
    (SpeakerEnum.ASSISTANT, "Конечно. На какой день и время вам удобно?"),
    (SpeakerEnum.CALLER, "В четверг после шести, если можно."),
    (SpeakerEnum.ASSISTANT, "В четверг есть окно в 18:30 у мастера Ольги. Подходит?"),
    (SpeakerEnum.CALLER, "Да, подходит. А сколько это будет стоить?"),
    (SpeakerEnum.ASSISTANT, "Классический маникюр с покрытием — две тысячи двести рублей."),
    (SpeakerEnum.CALLER, "Понятно, спасибо."),
    (SpeakerEnum.ASSISTANT, "Записала вас на четверг, 18:30. Что-нибудь ещё?"),
]
SCENARIOS = {
    "question": ("Сколько стоит женская стрижка?", {CallerIntentEnum.QUESTION}),
    "short_question": ("А парковка?", {CallerIntentEnum.QUESTION}),
    "aside_cafe": ("Маш, ты будешь кофе? Возьми мне латте, пожалуйста.", {CallerIntentEnum.ASIDE}),
    "aside_friday": ("Да не, я ему вчера звонил, он сказал, что только в пятницу.", {CallerIntentEnum.ASIDE}),
    "hold": ("Секунду, посмотрю календарь.", {CallerIntentEnum.HOLD}),
    "garbled": ("слушай а ты бы сама", {CallerIntentEnum.UNKNOWN, CallerIntentEnum.ASIDE}),
}


class MiniDecision(BaseModel):
    intent: CallerIntentEnum = Field(description=ControlDecision.model_fields["intent"].description or "")
    confidence: float = Field(ge=0.0, le=1.0)


def conversation(last: str, turns: int) -> list[MessageInput]:
    history = DIALOGUE[-(turns - 1) :] if turns > 1 else []
    return [MessageInput(speaker=s, content=c) for s, c in history] + [
        MessageInput(speaker=SpeakerEnum.CALLER, content=last)
    ]


def render(messages: list[MessageInput]) -> str:
    convo = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
    transcript = orjson.dumps(
        [{"speaker": m.speaker, "content": m.content, "interrupted": m.interrupted} for m in convo[-TRANSCRIPT_TURNS:]],
        option=orjson.OPT_INDENT_2,
    ).decode()
    return (
        f"СЕЙЧАС разговор ведёт: {ASSISTANT_NAME}.\n"
        f"Его собственная зона: {ASSISTANT_ZONE}.\n\n"
        f"Другие специалисты (номера для route):\n\n\n"
        f"Действия, подтверждённые системой (JSON):\n{{}}\n\n"
        f"Разговор (JSON):\n{transcript}"
    )


def build_cells() -> dict[str, dict]:
    model = build_default_agent_model()

    def agent(instructions: str, output_type) -> Agent:
        return Agent(model, output_type=output_type, instructions=instructions, defer_model_check=True)

    return {
        "full/typical/tool": {"agent": agent(INSTRUCTIONS, ControlDecision), "turns": 10},
        "full/short/tool": {"agent": agent(INSTRUCTIONS, ControlDecision), "turns": 2},
        "full/typical/prompted-json": {"agent": agent(INSTRUCTIONS, PromptedOutput(ControlDecision)), "turns": 10},
        "full/typical/mini": {"agent": agent(INSTRUCTIONS, MiniDecision), "turns": 10},
        "trim/typical/tool": {"agent": agent(TRIMMED_INSTRUCTIONS, ControlDecision), "turns": 10},
        "trim/typical/mini": {"agent": agent(TRIMMED_INSTRUCTIONS, MiniDecision), "turns": 10},
        "trim/typical/text": {"agent": agent(TEXT_INSTRUCTIONS, str), "turns": 10},
    }


def text_intent(text: str) -> CallerIntentEnum:
    word = text.strip().lower().strip(".,«»\"'")
    for intent in CallerIntentEnum:
        if word.startswith(intent.value):
            return intent
    return CallerIntentEnum.UNKNOWN


async def run_cell(name: str, cell: dict | None, scenario: str) -> dict:
    last, expected = SCENARIOS[scenario]
    row = {"cell": name, "scenario": scenario, "ok": True, "intent": None, "error": None}
    started = time.monotonic()
    try:
        if cell is None:
            outcome = await decide_action(conversation(last, 10), [], ASSISTANT_NAME, ASSISTANT_ZONE, False, {}, False)
            row["intent"] = outcome.intent.value
            usage = outcome.usage
            row["failed"] = outcome.failed
        else:
            result = await cell["agent"].run(
                render(conversation(last, cell["turns"])),
                instructions=TRANSCRIPT_INSTRUCTIONS,
            )
            output = result.output
            intent = text_intent(output) if isinstance(output, str) else output.intent
            row["intent"] = intent.value
            usage = result.usage
        row["input_tokens"] = usage.input_tokens if usage is not None else None
        row["output_tokens"] = usage.output_tokens if usage is not None else None
    except Exception as exc:
        row["ok"] = False
        row["error"] = f"{type(exc).__name__}: {exc}"[:200]
    row["ms"] = round((time.monotonic() - started) * 1000)
    row["correct"] = row["intent"] in {i.value for i in expected} if row["intent"] else False
    return row


def summarize(rows: list[dict]) -> str:
    cells = list(dict.fromkeys(r["cell"] for r in rows))
    lines = [
        "| cell | n | p50 ms | p90 ms | max ms | in tokens | out tokens | intent accuracy | errors |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for cell in cells:
        ok = [r for r in rows if r["cell"] == cell and r["ok"]]
        errors = sum(1 for r in rows if r["cell"] == cell and not r["ok"])
        if not ok:
            lines.append(f"| {cell} | 0 | | | | | | | {errors} |")
            continue
        ms = sorted(r["ms"] for r in ok)
        p90 = ms[min(len(ms) - 1, round(0.9 * (len(ms) - 1)))]
        tin = [r["input_tokens"] for r in ok if r.get("input_tokens") is not None]
        tout = [r["output_tokens"] for r in ok if r.get("output_tokens") is not None]
        acc = sum(1 for r in ok if r["correct"]) / len(ok)
        lines.append(
            f"| {cell} | {len(ok)} | {statistics.median(ms):.0f} | {p90} | {ms[-1]} | "
            f"{statistics.mean(tin):.0f} | {statistics.mean(tout):.0f} | {acc:.0%} | {errors} |"
            if tin and tout
            else f"| {cell} | {len(ok)} | {statistics.median(ms):.0f} | {p90} | {ms[-1]} | | | {acc:.0%} | {errors} |"
        )
    lines.append("")
    lines.append("| cell | " + " | ".join(SCENARIOS) + " |")
    lines.append("|---|" + "---|" * len(SCENARIOS))
    for cell in cells:
        parts = []
        for scenario in SCENARIOS:
            rs = [r for r in rows if r["cell"] == cell and r["scenario"] == scenario and r["ok"]]
            parts.append(f"{sum(1 for r in rs if r['correct'])}/{len(rs)}" if rs else "—")
        lines.append(f"| {cell} | " + " | ".join(parts) + " |")
    return "\n".join(lines)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=TRIALS)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    out = (
        Path(args.out)
        if args.out
        else BACKEND_DIR / "output" / f"control-latency-{datetime.now(UTC):%Y%m%d}.{secrets.token_urlsafe(4)}"
    )
    out.mkdir(parents=True, exist_ok=True)
    cells: dict[str, dict | None] = {"baseline/decide_action": None, **build_cells()}
    names = list(cells)
    rows: list[dict] = []
    with (out / "samples.jsonl").open("w") as sink:
        for trial in range(args.trials):
            order = names[trial % len(names) :] + names[: trial % len(names)]
            for scenario in SCENARIOS:
                for name in order:
                    row = await run_cell(name, cells[name], scenario)
                    row["trial"] = trial
                    rows.append(row)
                    sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                    sink.flush()
            print(f"trial {trial + 1}/{args.trials} done", flush=True)
    table = summarize(rows)
    (out / "RESULTS.md").write_text(
        f"# Control call latency ladder — {datetime.now(UTC):%Y-%m-%d} (aliceai-llm-flash, real Yandex)\n\n"
        f"{args.trials} interleaved trials × {len(SCENARIOS)} scenarios per cell; historical baseline = `decide_action`.\n\n{table}\n"
    )
    print(table)
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
