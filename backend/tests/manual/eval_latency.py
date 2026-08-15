import argparse
import asyncio
import base64
import time
from datetime import UTC, datetime

import httpx2
import orjson
import websockets

from src.ai.prompt_assembler import CONVERSATIONAL_RULES, PromptModeEnum, assemble_system_prompt
from src.handlers.call_helpers.pcm_audio import resample_pcm16

from ._voice_eval import FRAME_BYTES, HEADERS, RATE, RT_RATE, URL, _mulaw_channel, session_update, synth8k

PERSONA = "Ты — Марина, администратор стоматологической клиники «Улыбка». Помогаешь записаться на приём и отвечаешь на вопросы."
PRODUCTION_PROMPT = assemble_system_prompt(PERSONA, True, PromptModeEnum.VOICE, "marina", None, datetime.now(UTC))
ARMS = {
    "production": PRODUCTION_PROMPT,
    "full-prompt": f"{PERSONA}\n\n{CONVERSATIONAL_RULES}",
    "minimal": PERSONA,
}
QUERY = "Сколько стоит чистка зубов у вашего специалиста?"
VAD = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": 700}
FIRST_DELTA = "response.output_audio.delta"
SPEECH_STOP = "input_audio_buffer.speech_stopped"


async def _measure(instructions: str, caller8k) -> tuple[float, float] | None:
    pcm24 = resample_pcm16(caller8k.tobytes(), RATE, RT_RATE)
    events: dict[str, float] = {}
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(session_update(instructions, VAD)).decode())
        stop = asyncio.Event()

        async def recv() -> None:
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.3)
                except TimeoutError, websockets.ConnectionClosed:
                    continue
                ty = orjson.loads(raw).get("type", "")
                if ty in (SPEECH_STOP, FIRST_DELTA) and ty not in events:
                    events[ty] = time.perf_counter()
                if FIRST_DELTA in events:
                    return

        r = asyncio.create_task(recv())
        await asyncio.sleep(0.4)  # session.updated
        for i in range(0, len(pcm24), FRAME_BYTES):
            await ws.send(
                orjson.dumps(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(pcm24[i : i + FRAME_BYTES]).decode(),
                    }
                ).decode()
            )
            await asyncio.sleep(0.04)
        t_last = time.perf_counter()
        sil = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        for _ in range(90):  # up to ~3.6 s of trailing silence, or until first audio
            if FIRST_DELTA in events:
                break
            await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": sil}).decode())
            await asyncio.sleep(0.04)
        await asyncio.sleep(0.6)
        stop.set()
        r.cancel()
    if FIRST_DELTA not in events:
        return None
    t_first = events[FIRST_DELTA]
    inference = (t_first - events[SPEECH_STOP]) * 1000 if SPEECH_STOP in events else float("nan")
    return inference, (t_first - t_last) * 1000


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(int(len(xs) * p), len(xs) - 1)] if xs else float("nan")


async def main_async(n: int) -> None:
    with httpx2.Client() as c:
        caller = _mulaw_channel(await synth8k(QUERY, "filipp", c))
    print(
        f"First-token latency | {n} trials/arm | VAD silence={VAD['silence_duration_ms']}ms | model=speech-realtime-260528"
    )
    print("inference = model think-time (prompt-size sensitive); perceived = silence + inference (vs ~800ms bar)\n")
    print("  arm            inference p50/p95    perceived p50/p95")
    for arm, instr in ARMS.items():
        inf, perc = [], []
        for _ in range(n):
            m = await _measure(instr, caller)
            if m:
                inf.append(m[0])
                perc.append(m[1])
        print(
            f"  {arm:13s}  {_pct(inf, 0.5):5.0f} / {_pct(inf, 0.95):5.0f} ms     {_pct(perc, 0.5):5.0f} / {_pct(perc, 0.95):5.0f} ms   (n={len(inf)})"
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trials", type=int, default=6)
    args = p.parse_args()
    asyncio.run(main_async(args.trials))


if __name__ == "__main__":
    main()
