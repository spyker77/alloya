import argparse
import asyncio
import base64
import json
import struct
import sys
import time
import wave
from pathlib import Path

import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.enums.assistant import VOICE_AMPLUA_COMPATIBILITY, YandexVoiceEnum
from src.handlers.call_helpers.session import build_yandex_session_update

PROMPT_TEXT = "Скажи одно предложение: «Добро пожаловать. Чем могу помочь сегодня?»"
OUT_DIR = Path("/tmp/yandex_voice_amplua")
RATE = 24000
TIMEOUT = 30.0


def _spectral_proxy(pcm: bytes, rate: int) -> dict:
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    if len(samples) < 100:
        return {"lo_rms": 0, "hi_rms": 0, "hi_lo_ratio": 0}
    low = [(samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)]
    high = [(samples[i] - samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)]
    lo_rms = (sum(s * s for s in low) / len(low)) ** 0.5
    hi_rms = (sum(s * s for s in high) / len(high)) ** 0.5
    return {
        "lo_rms": round(lo_rms),
        "hi_rms": round(hi_rms),
        "hi_lo_ratio": round(hi_rms / lo_rms, 3) if lo_rms else 0,
    }


async def probe(voice: str, amplua: str) -> dict:
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
    url = f"wss://ai.api.cloud.yandex.net/v1/realtime?model={model_uri}"
    headers = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

    audio_chunks: list[bytes] = []
    error_msg: str | None = None
    first_delta_at: float | None = None
    last_delta_at: float | None = None
    connect_at = time.monotonic()

    session_update = build_yandex_session_update(
        voice=voice,
        amplua=amplua,
        system_message="Отвечай одним коротким предложением, как просили.",
        tools=[],
        turn_detection=None,
    )
    # Bench uses 24kHz; builder defaults match.
    try:
        async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
            await ws.send(json.dumps(session_update))
            await ws.send(
                json.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": PROMPT_TEXT}],
                        },
                    }
                )
            )
            await ws.send(json.dumps({"type": "response.create"}))

            async with asyncio.timeout(TIMEOUT):
                async for raw in ws:
                    evt = json.loads(raw)
                    et = evt.get("type", "")
                    if et == "response.output_audio.delta":
                        audio_chunks.append(base64.b64decode(evt.get("delta", "")))
                        now = time.monotonic()
                        if first_delta_at is None:
                            first_delta_at = now
                        last_delta_at = now
                    elif et == "response.done":
                        break
                    elif et == "error":
                        error_msg = evt.get("error", {}).get("message", "unknown error")
                        break
    except TimeoutError:
        error_msg = f"timeout after {TIMEOUT}s"
    except Exception as e:
        error_msg = f"{type(e).__name__}: {e}"

    pcm_bytes = b"".join(audio_chunks)
    duration_s = len(pcm_bytes) / (RATE * 2) if pcm_bytes else 0.0
    ttf_ms = (first_delta_at - connect_at) * 1000 if first_delta_at else None
    stream_ms = (last_delta_at - first_delta_at) * 1000 if first_delta_at and last_delta_at else None

    result = {
        "voice": voice,
        "amplua": amplua,
        "error": error_msg,
        "bytes": len(pcm_bytes),
        "duration_s": round(duration_s, 2),
        "ttf_ms": round(ttf_ms, 0) if ttf_ms is not None else None,
        "stream_ms": round(stream_ms, 0) if stream_ms is not None else None,
    }

    if pcm_bytes:
        result["spectral"] = _spectral_proxy(pcm_bytes, RATE)

    if pcm_bytes and not error_msg:
        path = OUT_DIR / f"{voice}_{amplua}.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)  # PCM16
            wav.setframerate(RATE)
            wav.writeframes(pcm_bytes)
        result["wav_path"] = str(path)

    return result


async def main(args: argparse.Namespace) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    voices = args.voices or [v.value for v in YandexVoiceEnum]
    results: list[dict] = []
    for voice in voices:
        try:
            v_enum = YandexVoiceEnum(voice)
        except ValueError:
            print(f"unknown voice: {voice} — skip")
            continue
        amplua_set = VOICE_AMPLUA_COMPATIBILITY[v_enum]
        amplua_values = [a.value for a in sorted(amplua_set, key=lambda a: a.value)]
        for amplua in amplua_values:
            print(f"→ {voice} / {amplua} ...")
            res = await probe(voice, amplua)
            results.append(res)
            if res["error"]:
                print(f"  ❌ {res['error']}")
            else:
                ttf = f"{res['ttf_ms']:.0f}" if res["ttf_ms"] is not None else "—"
                sp = res.get("spectral", {})
                band = f"  hi/lo={sp.get('hi_lo_ratio')}" if sp else ""
                print(f"  ✓ {res['bytes']} bytes  {res['duration_s']}s  ttf={ttf}ms{band}  → {res.get('wav_path')}")

    print("\n=== Summary")
    failed = [r for r in results if r["error"]]
    print(f"  combos tested: {len(results)}")
    print(f"  ok: {len(results) - len(failed)}")
    print(f"  failed: {len(failed)}")
    for r in failed:
        print(f"    {r['voice']}/{r['amplua']}: {r['error']}")
    print(f"\nWAV files in {OUT_DIR} — listen for amplua differences (neutral vs friendly vs good etc).")
    # Also assert that every catalog combo is callable.
    for combo in results:
        if combo["error"] and "Unknown role" in (combo["error"] or ""):
            # Catalog drift — script should fail.
            return 2
    return 0 if not failed else 1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Iterate every Yandex voice/amplua combo from VOICE_AMPLUA_COMPATIBILITY and capture WAVs."
    )
    p.add_argument("--voices", nargs="*", help="Restrict to specific voices (default: all YandexVoiceEnum values).")
    return p.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
