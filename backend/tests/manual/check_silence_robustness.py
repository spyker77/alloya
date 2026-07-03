import argparse
import asyncio
import base64
import contextlib
import json
import os

import httpx
import numpy as np
import websockets

from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers, get_or_create_assistant_by_name
from ._voice_eval import BABBLE_VOICES, RATE, _synth8k

API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")  # in-container: http://backend:8000
TOKEN_SUBPROTOCOL_PREFIX = "access_token."
APP_SUBPROTOCOL = "alloya.v1"
ASSISTANT_NAME = "Silence Robustness Test"
PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_MS / 1000)
GREETING_TIMEOUT = 30.0

# Long silence timeout so the legit idle-end doesn't mask a phantom-driven end during the noise window.
ASSISTANT_CONFIG = {
    "description": "Silence/phantom robustness probe.",
    "system_prompt": "Ты — дружелюбный голосовой ассистент. Отвечай кратко.",
    "language": "ru",
    "voice": "lera",
    "amplua": "neutral",
    "llm_model": "speech-realtime-260528",
    "vad_mode": "medium",
    "silence_timeout_seconds": 120,
    "max_duration_seconds": 120,
    "first_message": "Здравствуйте! Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": False,
}


def _noise_frames(seconds: float, dbfs: float, seed: int = 7) -> list[bytes]:
    rng = np.random.default_rng(seed)
    amp = (10 ** (dbfs / 20.0)) * 32767 if dbfs > -120 else 0.0
    total = int(seconds * PCM_RATE)
    pcm = (rng.normal(0.0, amp, total) if amp else np.zeros(total)).clip(-32768, 32767).astype("<i2").tobytes()
    return [pcm[i : i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]


BABBLE_LINES = [
    "да я вчера ходил в магазин и купил всё что нужно",
    "нет ну ты представляешь что она мне вчера сказала",
    "в общем короче мы решили поехать туда на выходных",
    "слушай а когда у нас там эта встреча назначена была",
    "погоди я не понял ты вообще о чём сейчас говоришь",
]


def _babble_frames(seconds: float, dbfs: float) -> list[bytes]:
    with httpx.Client(timeout=30) as client:
        clips = [
            _synth8k(BABBLE_LINES[i % len(BABBLE_LINES)], v, client).astype(np.float64)
            for i, v in enumerate(BABBLE_VOICES)
        ]
    total8 = int(seconds * RATE)
    track = np.zeros(total8)
    rng = np.random.default_rng(3)
    for clip in clips:  # overlap voices at random offsets → unintelligible background hum
        pos = int(rng.uniform(0, 1.0) * RATE)
        while pos < total8:
            seg = clip[: max(0, total8 - pos)]
            track[pos : pos + len(seg)] += seg
            pos += len(clip) + int(rng.uniform(0.2, 0.8) * RATE)
    peak = float(np.max(np.abs(track))) or 1.0
    track = track / peak * ((10 ** (dbfs / 20.0)) * 32767)
    pcm8 = track.clip(-32768, 32767)
    pcm24 = np.interp(np.linspace(0, len(pcm8) - 1, len(pcm8) * 3), np.arange(len(pcm8)), pcm8)
    raw = pcm24.astype("<i2").tobytes()
    return [raw[i : i + FRAME_BYTES] for i in range(0, len(raw), FRAME_BYTES)]


MONOLOGUE_LINES = [  # run-on complaint with no long pauses — must NOT trip the silence timeout mid-speech
    "и вот значит я вчера пришёл к вам в клинику а там очередь огромная и я стоял ждал минут сорок наверное",
    "и никто ко мне не подошёл ничего не спросил а я же записывался заранее по телефону ещё на прошлой неделе",
    "потом выяснилось что моей записи вообще нет в системе хотя мне присылали смс с подтверждением и временем",
    "и я хочу понять как так вышло и кто мне компенсирует потраченное время потому что я отпрашивался с работы",
]


def _monologue_frames(seconds: float, dbfs: float) -> list[bytes]:
    with httpx.Client(timeout=30) as client:
        clips = [_synth8k(line, "zahar", client).astype(np.float64) for line in MONOLOGUE_LINES]
    gap = np.zeros(int(0.15 * RATE))  # shorter than every silence_duration preset → VAD hears one utterance
    track = np.concatenate([np.concatenate([clip, gap]) for clip in clips])
    reps = int(np.ceil(seconds * RATE / len(track)))
    track = np.tile(track, max(1, reps))[: int(seconds * RATE)]
    peak = float(np.max(np.abs(track))) or 1.0
    track = track / peak * ((10 ** (dbfs / 20.0)) * 32767)
    pcm8 = track.clip(-32768, 32767)
    pcm24 = np.interp(np.linspace(0, len(pcm8) - 1, len(pcm8) * 3), np.arange(len(pcm8)), pcm8)
    raw = pcm24.astype("<i2").tobytes()
    return [raw[i : i + FRAME_BYTES] for i in range(0, len(raw), FRAME_BYTES)]


FRAME_SOURCES = {"noise": _noise_frames, "babble": _babble_frames, "monologue": _monologue_frames}


async def run(base_url: str, assistant_id: str, token: str, seconds: float, dbfs: float, mode: str) -> dict:
    ws_url = f"{base_url.replace('http', 'ws')}/api/playground/web-call?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    result: dict = {"phantoms": [], "call_ended": None, "greeting": None}

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:
        # 1) wait for greeting so the session is warm and the assistant has "spoken"
        with contextlib.suppress(asyncio.TimeoutError):
            while result["greeting"] is None:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=GREETING_TIMEOUT))
                if msg.get("type") == "transcript" and msg.get("speaker") == "assistant":
                    result["greeting"] = msg.get("text")

        stop = asyncio.Event()

        async def reader() -> None:
            try:
                while not stop.is_set():
                    msg = json.loads(await ws.recv())
                    if msg.get("type") == "transcript" and msg.get("speaker") == "user":
                        result["phantoms"].append(msg.get("text"))  # in noise/babble modes a caller turn = phantom
                        label = "caller transcript" if mode == "monologue" else "⚠️  PHANTOM caller transcript"
                        print(f"  {label}: {msg.get('text')!r}")
                    elif msg.get("type") == "call_ended":
                        result["call_ended"] = msg.get("reason")
                        print(f"  🔚 call_ended: {msg.get('reason')}")
                        stop.set()
            except websockets.ConnectionClosed, asyncio.CancelledError:
                pass

        async def streamer() -> None:
            frames = FRAME_SOURCES[mode](seconds, dbfs)
            for frame in frames:
                if stop.is_set():
                    return
                await ws.send(json.dumps({"type": "audio", "audio": base64.b64encode(frame).decode()}))
                await asyncio.sleep(FRAME_MS / 1000)  # real-time pace

        rd = asyncio.create_task(reader())
        await streamer()
        await asyncio.sleep(3.0)  # give a late phantom/END a moment to arrive
        stop.set()
        rd.cancel()
        with contextlib.suppress(Exception):
            await rd
    return result


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=90.0, help="How long to stream")
    ap.add_argument("--dbfs", type=float, default=-45.0, help="Level in dBFS (-120 = pure digital silence)")
    ap.add_argument(
        "--mode",
        choices=sorted(FRAME_SOURCES),
        default="noise",
        help="noise: white noise; babble: background voices (phantom trigger); monologue: run-on caller speech (silence-timeout guard)",
    )
    ap.add_argument("--email", default=DEFAULT_EMAIL)
    ap.add_argument("--password", default=DEFAULT_PASSWORD)
    args = ap.parse_args()

    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, args.email, args.password)
    token = auth["Authorization"].removeprefix("Bearer ")
    config = dict(ASSISTANT_CONFIG)
    name = ASSISTANT_NAME
    if args.mode == "monologue":
        # A 30s timeout against a longer continuous story: pre-D3 the monitor cut the caller mid-sentence.
        config["silence_timeout_seconds"] = 30
        name = f"{ASSISTANT_NAME} 30s"
    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth, name, config)

    print(f"\nStreaming {args.seconds:.0f}s of {args.mode} @ {args.dbfs:.0f} dBFS…\n" + "─" * 60)
    res = await run(API_BASE_URL, assistant_id, token, args.seconds, args.dbfs, args.mode)

    print("\n" + "═" * 60)
    print(f"  greeting          : {res['greeting'] or '(none)'}")
    print(f"  caller transcripts : {len(res['phantoms'])}  {res['phantoms'][:5] or ''}")
    print(f"  call_ended reason  : {res['call_ended'] or '(stayed open)'}")
    if args.mode == "monologue":
        ok = res["call_ended"] is None
        print(
            f"\n  VERDICT: {'✅ survived — a speaking caller is not cut by the silence timeout' if ok else '❌ hung up on a speaking caller'}"
        )
    else:
        ok = not res["phantoms"] and res["call_ended"] is None
        print(
            f"\n  VERDICT: {'✅ CLEAN — no phantom and no spurious end' if ok else '❌ phantom/spurious-end reproduced'}"
        )


if __name__ == "__main__":
    asyncio.run(main())
