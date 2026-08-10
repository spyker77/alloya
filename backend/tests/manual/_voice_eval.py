import asyncio
import base64
import os
import re
import time

import httpx2
import numpy as np
import orjson
import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.infrastructure.speechkit import TTS_PREVIEW_TIMEOUT_SECONDS, get_ai_studio

SYNTH_V1 = "v1"
SYNTH_V3 = "v3"
SYNTH_BACKEND = os.environ.get("VOICE_EVAL_SYNTH", SYNTH_V1)

TTS_URL = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
STT_URL = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"
RATE = 8000  # telephony G.711
RT_RATE = 24000  # Yandex realtime input/output PCM
FRAME_BYTES = int(RT_RATE * 2 * 0.04)  # 40 ms @24k
URL = f"wss://ai.api.cloud.yandex.net/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}
LISTEN = "Ты — ассистент. Внимательно слушай собеседника."

# Realistic RU booking-domain utterances (clinics / salons / services).
UTTERANCES = [
    "Здравствуйте, я хочу записаться на приём к стоматологу",
    "Запишите меня к врачу на завтра в три часа дня",
    "Можно перенести мою запись на пятницу на утро",
    "Меня зовут Ольга Николаевна Петрова",
    "Мой номер телефона восемь девятьсот двенадцать сорок пять шестьдесят семь",
    "Сколько стоит чистка зубов у вашего специалиста",
    "Я записан на десять утра, но опаздываю минут на двадцать",
    "Мне нужна женская стрижка и окрашивание корней",
    "Подскажите, вы работаете в воскресенье",
    "Адрес у вас улица Ленина дом пятнадцать корпус два",
    "Хочу отменить запись на сегодня, планы поменялись",
    "Есть ли свободное время у мастера маникюра на выходных",
    "Запишите на массаж спины на следующий вторник вечером",
    "У меня болит зуб, можно попасть сегодня без записи",
    "Сколько будет стоить приём терапевта с анализами",
    "Меня интересует УЗИ брюшной полости, когда можно прийти",
    "Добрый день, я хотел бы уточнить график работы клиники",
    "Можно записать мою дочь к педиатру на четверг",
    "Перезвоните мне пожалуйста после шести вечера",
    "Я оплатил картой, но чек на почту не пришёл",
    "Нужна консультация косметолога по поводу чистки лица",
    "Запишите меня на приём двадцать третьего числа в полдень",
    "Как проехать к вам от станции метро Проспект Мира",
    "У вас есть скидки для постоянных клиентов",
    "Хочу записаться на педикюр к Ирине на субботу",
    "Подтвердите пожалуйста мою запись на завтра",
    "Мне нужно продлить абонемент ещё на три месяца",
    "Можно оплатить приём наличными на месте",
    "Я звоню по поводу результатов моих анализов крови",
    "Запишите на комплексную уборку квартиры в пятницу",
]
BABBLE_VOICES = ["alena", "jane", "omazh", "zahar", "ermil"]

_UNITS = {"ноль": 0, "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
          "шесть": 6, "семь": 7, "восемь": 8, "девять": 9}  # fmt: skip
_TEENS = {"десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
          "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19}  # fmt: skip
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
         "восемьдесят": 80, "девяносто": 90}  # fmt: skip
_HUNDREDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600,
             "семьсот": 700, "восемьсот": 800, "девятьсот": 900}  # fmt: skip
_NUMWORDS = {**_UNITS, **_TEENS, **_TENS, **_HUNDREDS}


def _words_to_digits(tokens: list[str]) -> list[str]:
    # Fold runs of RU number-words into a digit token so "три"/"3" compare equal (applied to both ref and hyp).
    out: list[str] = []
    acc, active = 0, False
    for tok in tokens:
        if tok in _NUMWORDS:
            acc += _NUMWORDS[tok]
            active = True
        elif tok in ("тысяча", "тысячи", "тысяч"):
            acc = (acc or 1) * 1000
            active = True
        else:
            if active:
                out.append(str(acc))
                acc, active = 0, False
            out.append(tok)
    if active:
        out.append(str(acc))
    return out


def _normalize(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    return _words_to_digits(re.sub(r"[^\w\s]", " ", text).split())


def _edit_distance(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def _wer(ref: str, hyp: str) -> float:
    r = _normalize(ref)
    return _edit_distance(r, _normalize(hyp)) / max(len(r), 1)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-9))


async def synth8k(text: str, voice: str, client: httpx2.Client) -> np.ndarray:
    if SYNTH_BACKEND == SYNTH_V3:
        sk = get_ai_studio().speechkit
        tts = sk.text_to_speech(voice=voice, audio_format=sk.AudioFormat.PCM16(RATE), loudness_normalization="lufs")
        result = await tts.run(text, timeout=TTS_PREVIEW_TIMEOUT_SECONDS)
        return np.frombuffer(result.data, dtype=np.int16)
    return _synth8k(text, voice, client)


def _synth8k(text: str, voice: str, client: httpx2.Client) -> np.ndarray:
    r = client.post(
        TTS_URL,
        headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
        data={
            "text": text,
            "lang": "ru-RU",
            "voice": voice,
            "format": "lpcm",
            "sampleRateHertz": "48000",
            "folderId": CONFIG.YANDEX_FOLDER_ID,
        },
        timeout=60,
    )
    r.raise_for_status()
    return np.frombuffer(resample_pcm16(r.content, 48000, RATE), dtype=np.int16)


def _pink(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    spec = np.fft.rfft(rng.normal(0, 1, n))
    f = np.fft.rfftfreq(n, 1 / RATE)
    spec /= np.sqrt(np.maximum(f, 1.0))  # 1/f power
    return np.fft.irfft(spec, n)


def _hum(n: int) -> np.ndarray:
    t = np.arange(n) / RATE
    return sum(np.sin(2 * np.pi * f * t) / (i + 1) for i, f in enumerate((50, 150, 250, 350)))


def _babble(n: int, sources: list[np.ndarray], seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros(n)
    for src in sources:
        tiled = np.tile(src.astype(np.float64), int(np.ceil(n / len(src))))[:n]
        out += np.roll(tiled, rng.integers(0, n))
    return out


def _mix(speech: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    noise = noise[: len(speech)]
    noise = noise * ((_rms(speech) / (10 ** (snr_db / 20))) / (_rms(noise) + 1e-9))
    return np.clip(speech.astype(np.float64) + noise, -32768, 32767).astype(np.int16)


def _noise_int16(kind: str, n: int, dbfs: float, seed: int, babble_src: list[np.ndarray]) -> np.ndarray:
    base = {"pink": lambda: _pink(n, seed), "hum": lambda: _hum(n), "babble": lambda: _babble(n, babble_src, seed)}[
        kind
    ]()
    scaled = base * ((32768.0 * 10 ** (dbfs / 20)) / (_rms(base) + 1e-9))
    return np.clip(scaled, -32768, 32767).astype(np.int16)


def _mulaw_channel(pcm8k: np.ndarray) -> np.ndarray:
    # Round-trip G.711 mu-law: production decodes the carrier's mu-law, so evals must run on mu-law-shaped audio.
    return np.frombuffer(ulaw2lin(lin2ulaw(pcm8k.tobytes())), dtype=np.int16)


async def _stt(pcm: np.ndarray, client: httpx2.AsyncClient, sem: asyncio.Semaphore) -> str:
    async with sem:
        for _ in range(3):
            try:
                r = await client.post(
                    STT_URL,
                    params={
                        "folderId": CONFIG.YANDEX_FOLDER_ID,
                        "lang": "ru-RU",
                        "format": "lpcm",
                        "sampleRateHertz": str(RATE),
                    },
                    headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
                    content=pcm.tobytes(),
                    timeout=60,
                )
                if r.status_code == 200:
                    return r.json().get("result", "")
            except Exception:
                await asyncio.sleep(1.0)
        return ""


def session_update(instructions: str, vad: dict, tools: list[dict] | None = None) -> dict:
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": {"format": {"type": "audio/pcm", "rate": RT_RATE}, "turn_detection": vad},
                "output": {"format": {"type": "audio/pcm", "rate": RT_RATE}, "voice": "marina"},
            },
            "instructions": instructions,
            "tools": tools or [],
        },
    }


async def stream_8k(ws, pcm8k: np.ndarray) -> None:
    """Stream 8k PCM (resampled to 24k) at real-time pace, then ~1.6 s of trailing silence to close the turn."""
    pcm24 = resample_pcm16(pcm8k.tobytes(), RATE, RT_RATE)
    for i in range(0, len(pcm24), FRAME_BYTES):
        await ws.send(
            orjson.dumps(
                {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm24[i : i + FRAME_BYTES]).decode()}
            ).decode()
        )
        await asyncio.sleep(0.04)
    sil = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(40):
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": sil}).decode())
        await asyncio.sleep(0.04)


async def run_session(
    segments: list[tuple[str, np.ndarray]], vad: dict, instructions: str, tail_wait: float
) -> tuple[list, dict]:
    """Stream labelled 8k segments in order; return (events=[(t,type)], marks={label.start/.end})."""
    events: list[tuple[float, str]] = []
    marks: dict[str, float] = {}
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(session_update(instructions, vad)).decode())
        t0 = time.perf_counter()
        stop = asyncio.Event()

        async def receiver() -> None:
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.4)
                except TimeoutError, websockets.ConnectionClosed:
                    continue
                events.append((time.perf_counter() - t0, orjson.loads(raw).get("type", "")))

        recv = asyncio.create_task(receiver())
        await asyncio.sleep(0.4)
        for label, pcm8 in segments:
            marks[f"{label}.start"] = time.perf_counter() - t0
            await stream_8k(ws, pcm8)
            marks[f"{label}.end"] = time.perf_counter() - t0
        await asyncio.sleep(tail_wait)
        stop.set()
        recv.cancel()
        try:  # noqa: SIM105
            await recv
        except asyncio.CancelledError:
            pass
    return events, marks
