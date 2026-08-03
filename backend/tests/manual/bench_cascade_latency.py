import argparse
import asyncio
import base64
import statistics
import sys
import time

import httpx2
import orjson

from src.ai.models import get_chat_model
from src.config import CONFIG
from src.infrastructure.yandex import get_yandex_vector_store_client

from ._conversation_spec import _salon_config

REALTIME_FIRST_AUDIO_MS = (
    1088  # `make manual M=probe_yandex_endpointing ARGS="--sweep ..."` median at silence_duration_ms=900
)
VAD_WINDOW_MS = 900

TURNS = [
    "Здравствуйте, я хочу записаться на женскую стрижку на завтра",
    "Сколько стоит сложное окрашивание?",
    "А маникюр у вас делают?",
]


async def llm_ttft_ms(prompt: str) -> tuple[float, str]:
    # Time to the FIRST text token — what actually gates when TTS can start in a cascade.
    client = get_yandex_vector_store_client()
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{get_chat_model('speech-realtime-260528')}/latest"
    started = time.monotonic()
    first = None
    text = ""
    stream = await client.responses.create(
        model=model_uri,
        instructions="Ты — администратор салона красоты. Отвечай ОДНОЙ короткой фразой, как в разговоре вслух.",
        input=[{"role": "user", "content": prompt}],
        stream=True,
    )
    async for ev in stream:
        if getattr(ev, "type", "") == "response.output_text.delta":
            if first is None:
                first = time.monotonic()
            text += getattr(ev, "delta", "") or ""
    return ((first or time.monotonic()) - started) * 1000, text.strip()


async def tts_ms(text: str) -> tuple[float, float, float]:
    headers = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}", "x-folder-id": CONFIG.YANDEX_FOLDER_ID}
    body = {
        "text": text,
        "outputAudioSpec": {"rawAudio": {"audioEncoding": "LINEAR16_PCM", "sampleRateHertz": 24000}},
        "hints": [{"voice": "marina"}, {"role": "neutral"}],
        "loudnessNormalizationType": "LUFS",
        "unsafeMode": True,
    }
    started = time.monotonic()
    first = None
    total = 0
    async with (
        httpx2.AsyncClient(timeout=30.0) as client,
        client.stream("POST", CONFIG.SPEECHKIT_TTS_URL, headers=headers, content=orjson.dumps(body)) as r,
    ):
        async for line in r.aiter_lines():
            if not line.strip():
                continue
            chunk = (orjson.loads(line).get("result") or {}).get("audioChunk", {}).get("data")
            if chunk:
                if first is None:
                    first = time.monotonic()
                total += len(base64.b64decode(chunk))
    end = time.monotonic()
    return ((first or end) - started) * 1000, (end - started) * 1000, total / 2 / 24000


def summarize(label: str, values: list[float]) -> None:
    if not values:
        print(f"  {label:<26} (no samples)")
        return
    print(f"  {label:<26} median {statistics.median(values):7.0f} ms   min {min(values):6.0f}   max {max(values):6.0f}")


async def main_async(repeats: int) -> int:
    _salon_config()  # import-time sanity: the spec module loads
    llm, tts, tts_full, totals = [], [], [], []
    print(f"Cascade legs against real Yandex, {repeats} rep(s) over {len(TURNS)} turns.\n")
    for turn in TURNS:
        for _ in range(repeats):
            ttft, answer = await llm_ttft_ms(turn)
            if not answer:
                print(f"  ! empty answer for {turn[:32]!r} — skipped")
                continue
            tts_first, tts_all, audio_s = await tts_ms(answer)
            llm.append(ttft)
            tts.append(tts_first)
            tts_full.append(tts_all)
            totals.append(ttft + tts_first)
            print(
                f"  {turn[:30]:<32} llm_ttft={ttft:6.0f}  tts_first={tts_first:6.0f}  "
                f"tts_all={tts_all:6.0f}  ({audio_s:.1f}s)"
            )

    print()
    summarize("LLM time-to-first-token", llm)
    summarize("TTS time-to-first-chunk", tts)
    summarize("TTS whole-utterance", tts_full)
    summarize("cascade after endpointing", totals)
    print()
    print(
        f"  realtime, same anchor      median {REALTIME_FIRST_AUDIO_MS:7.0f} ms   (make manual M=probe_yandex_endpointing --sweep, 900ms window)"
    )
    if totals:
        delta = statistics.median(totals) - REALTIME_FIRST_AUDIO_MS
        verdict = "CASCADE SLOWER" if delta > 0 else "CASCADE FASTER"
        print(f"  → {verdict} by {abs(delta):.0f} ms after the shared {VAD_WINDOW_MS}ms VAD window")
    print(
        "\nNOTE: STT is NOT measured — there is no standalone SpeechKit STT client in this codebase; today STT\n"
        "arrives inside the realtime socket. A real cascade adds streaming recognition on top of the numbers\n"
        "above, so treat this total as the cascade's BEST case, not its expected case."
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Is a cascaded STT→LLM→TTS pipeline affordable? (real Yandex)")
    parser.add_argument("--repeats", type=int, default=3, help="samples per turn")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args.repeats)))


if __name__ == "__main__":
    main()
