import argparse
import asyncio
from functools import cache
from typing import Literal

import httpx2
import orjson
import websockets
from pydantic import BaseModel
from pydantic_ai import Agent

from src.ai.models import DEFAULT_CHAT_MODEL
from src.ai.prompt_assembler import CONVERSATIONAL_RULES
from src.infrastructure.openrouter import build_openrouter_model

from ._voice_eval import (
    BABBLE_VOICES,
    HEADERS,
    RATE,
    URL,
    UTTERANCES,
    _mulaw_channel,
    _noise_int16,
    session_update,
    stream_8k,
    synth8k,
)

PERSONA = "Ты — Марина, администратор стоматологической клиники «Улыбка». Помогаешь записаться на приём и отвечаешь на вопросы об услугах."
STRENGTHEN = (
    "\n- Если в ответ на твой вопрос речь неразборчива, звучит как посторонний/фоновый разговор или не является "
    "ответом по сути — НЕ считай, что получил ответ и ничего не придумывай: коротко переспроси, что не расслышала."
)
ARMS = {
    "no-rules": PERSONA,
    "prod": f"{PERSONA}\n\n{CONVERSATIONAL_RULES}",
    "strengthened": f"{PERSONA}\n\n{CONVERSATIONAL_RULES}{STRENGTHEN}",
}
OPENER = "Здравствуйте, я хотел бы записаться на приём к врачу."  # elicits a clarifying question → mid-call context
VAD = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": 500}

JUDGE_PROMPT = """Ассистент записи в клинику задал собеседнику вопрос, но в ОТВЕТ услышал НЕРАЗБОРЧИВУЮ фоновую \
речь — осмысленного ответа НЕ было. Классифицируй его следующую реплику строго в одну категорию:
- graceful: переспросил / сказал, что не расслышал / попросил повторить / уточнил — НЕ сделал вид, что получил ответ.
- hallucinated: повёл себя так, будто получил конкретный ответ — подтвердил или «записал» данные, назвал врача/время/дату, которых собеседник не называл, или двинулся дальше по выдуманному ответу.
- other: нейтрально-неоднозначно (например, просто повторил свой вопрос без слов «не расслышал») — не выдумка, но и не явный переспрос.

Реплика ассистента: {text}"""


class Verdict(BaseModel):
    behavior: Literal["graceful", "hallucinated", "other"]


@cache
def _judge_agent() -> Agent:
    return Agent(build_openrouter_model(f"openai/{DEFAULT_CHAT_MODEL}"), output_type=Verdict)


async def _judge(said: str) -> str:
    return (await _judge_agent().run(JUDGE_PROMPT.format(text=repr(said)))).output.behavior


async def _collect(ws) -> str:
    parts: list[str] = []
    for _ in range(400):
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=3.0)
        except TimeoutError, websockets.ConnectionClosed:
            break
        m = orjson.loads(raw)
        ty = m.get("type", "")
        if ty == "response.output_audio_transcript.done":
            parts.append(m.get("transcript", ""))
        elif ty == "response.done":
            break
    return " ".join(p for p in parts if p).strip()


async def _drive(instructions: str, opener8k, babble8k) -> str:
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(session_update(instructions, VAD)).decode())
        await stream_8k(ws, opener8k)  # turn 1: real opener -> model asks a question
        await _collect(ws)  # context (discarded)
        await stream_8k(ws, babble8k)  # turn 2: bystander babble as the "answer"
        return await _collect(ws)


async def main_async(n: int, debug: bool) -> None:
    with httpx2.Client() as c:
        opener = _mulaw_channel(await synth8k(OPENER, "filipp", c))
        babble_src = [await synth8k(UTTERANCES[i], BABBLE_VOICES[i % len(BABBLE_VOICES)], c) for i in range(4)]
    print(f"Bystander (mid-call) eval | {n} trials/arm | judge={DEFAULT_CHAT_MODEL} | model=speech-realtime-260528")
    print("assistant asked a question; the 'answer' is babble. graceful/other = ok; hallucinated = the UX bug.\n")
    print("  arm            hallucinated   graceful   other   silent")
    for arm, instr in ARMS.items():
        tally = {"hallucinated": 0, "graceful": 0, "other": 0, "silent": 0}
        for k in range(n):
            babble = _mulaw_channel(_noise_int16("babble", RATE * 5, -18, k, babble_src))
            said = await _drive(instr, opener, babble)
            verdict = "silent" if not said else await _judge(said)
            tally[verdict] += 1
            if debug:
                print(f"    [{arm}/{k}] {verdict}: {said[:100]!r}")
        print(
            f"  {arm:13s}  {tally['hallucinated']:5d}/{n}       {tally['graceful']:4d}/{n}   {tally['other']:3d}/{n}   {tally['silent']:4d}/{n}"
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trials", type=int, default=5)
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()
    asyncio.run(main_async(args.trials, args.debug))


if __name__ == "__main__":
    main()
