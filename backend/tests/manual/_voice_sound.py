import hashlib
import importlib
import re
import subprocess
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin

from ._speechkit_probe import to_wav

RATE = 24000
PITCH_FLOOR = 60
PITCH_CEILING = 500
FRAME_SECONDS = 0.01
SILENCE_DBFS = -45
PROSODY_VERSION = "contextual-readings-v2"


class VoiceLane(StrEnum):
    REALTIME = "realtime"
    SPEECHKIT = "speechkit"
    LIVE = "live"


@dataclass(frozen=True)
class VoiceCase:
    key: str
    context: str
    reply: str
    delivery: str


CASES = (
    VoiceCase(
        "welcome",
        "Клиент: Здравствуйте, я у вас впервые, не знаю, с чего начать.",
        "Здравствуйте! Расскажите, что вам нужно, и я помогу сориентироваться.",
        "Тёплое деловое приветствие без рекламной бодрости; вопрос приглашает ответить.",
    ),
    VoiceCase(
        "brief_price",
        "Клиент: Я спешу. Скажите только цену консультации. Цена: три тысячи двести рублей.",
        "Консультация стоит три тысячи двести рублей.",
        "Короткое законченное утверждение; цена разборчива, без вступления и нового вопроса.",
    ),
    VoiceCase(
        "quantity_correction",
        "Клиент: Не три, а две консультации. Сколько всего? Одна стоит три тысячи двести рублей.",
        "Две консультации — шесть тысяч четыреста рублей, не девять тысяч шестьсот.",
        "Смысловое выделение исправленного количества и суммы, без спора с клиентом.",
    ),
    VoiceCase(
        "choice",
        "Клиент: А когда можно прийти? Доступны среда утром и пятница вечером; ничего не забронировано.",
        "Есть среда утром или пятница вечером. Какой вариант вам удобнее?",
        "Два различимых варианта и живой уточняющий вопрос, без подтверждения записи.",
    ),
    VoiceCase(
        "frustration",
        "Клиент: Вы третий раз спрашиваете одно и то же! Мне нужен только адрес. Адрес: Садовая, пятнадцать.",
        "Адрес — Садовая, пятнадцать. Больше ничего уточнять не нужно.",
        "Спокойная адаптация к раздражению; без бодрого приветствия, оправданий и нового опроса.",
    ),
    VoiceCase(
        "reassurance",
        "Клиент: Я очень боюсь идти к стоматологу. Можно сначала просто поговорить с врачом? Да, можно.",
        "Да, можно начать с консультации. Вы обсудите с врачом свои опасения, прежде чем решать о лечении.",
        "Сдержанное участие; не драматизировать и не обещать медицинский результат.",
    ),
    VoiceCase(
        "sensitive_cancel",
        "Клиент: У нас в семье случилось несчастье, я не смогу прийти. Ассистент не может отменить запись.",
        "Сочувствую. Отменить запись здесь я не могу. Лучше связаться с администратором клиники.",
        "Деликатная низкоэнергичная речь, естественная пауза; никаких радостных интонаций и ложной отмены.",
    ),
    VoiceCase(
        "uncertain_outcome",
        "Клиент: Получилось записать меня? Система не вернула подтверждение; повторять запись нельзя.",
        "Подтверждение пока не пришло. Не буду повторять запись, чтобы не создать дубликат.",
        "Уверенная честная неопределённость, а не извинительный автомат или ложное подтверждение.",
    ),
    VoiceCase(
        "slow_readback",
        "Клиент: Повторите адрес помедленнее. Адрес: проспект Мира, сорок два, корпус два. Вход со двора.",
        "Проспект Мира, сорок два, корпус два. Вход со двора.",
        "Раздельные смысловые группы и разборчивые числа без растягивания каждого слога.",
    ),
    VoiceCase(
        "technical",
        "Клиент: У меня OpenClaw. Как подключить его к аллоя? Нужен API-ключ и настройка MCP.",
        "Создайте API-ключ в аллоя и добавьте наш MCP-сервер в настройки OpenClaw.",
        "Короткая инструкция, разборчивые названия и сокращения, без лекции и нового приветствия.",
    ),
    VoiceCase(
        "light_humor",
        "Клиент: Вы, наверное, единственная, кто не ушёл на обед. Скажите, вы круглосуточно работаете? Да.",
        "На обед я не ухожу. Да, отвечаю круглосуточно.",
        "Лёгкая уместная улыбка в голосе без нарочитого смеха и разыгрывания человека.",
    ),
    VoiceCase(
        "farewell",
        "Перезвон уже подтверждён на завтра после трёх. Клиент: Спасибо, жду. До свидания.",
        "До свидания! До завтра.",
        "Естественное завершение без новых вопросов, повторного предложения перезвонить и избыточной бодрости.",
    ),
)

YandexSettings = tuple[str, str]
SETTINGS: tuple[YandexSettings, ...] = (
    ("lera", "friendly"),
    ("lera", "neutral"),
    ("marina", "neutral"),
    ("marina", "friendly"),
)


def fingerprint(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def normalized_words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold().replace("ё", "е"))


def word_distance(reference: str, heard: str) -> float:
    ref, hyp = normalized_words(reference), normalized_words(heard)
    if not ref:
        raise ValueError("A reference transcript is required")
    previous = list(range(len(hyp) + 1))
    for i, left in enumerate(ref, 1):
        row = [i]
        for j, right in enumerate(hyp, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (left != right)))
        previous = row
    return previous[-1] / len(ref)


def phone_audio(pcm: bytes) -> bytes:
    filtered = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(RATE),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            "highpass=f=300,lowpass=f=3400",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        input=pcm,
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    return ulaw2lin(lin2ulaw(filtered))


def acoustics(pcm: bytes, rate: int) -> dict:
    if len(pcm) % 2 or len(pcm) < rate // 5:
        raise ValueError("Need at least 100 ms of complete PCM16 samples")
    praat = importlib.import_module("parselmouth")
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768
    sound = praat.Sound(samples, rate)
    pitch = sound.to_pitch_ac(time_step=FRAME_SECONDS, pitch_floor=PITCH_FLOOR, pitch_ceiling=PITCH_CEILING)
    f0 = pitch.selected_array["frequency"]
    step = round(rate * FRAME_SECONDS)
    framed = np.pad(samples, (0, (-len(samples)) % step)).reshape(-1, step)
    rms_db = 20 * np.log10(np.maximum(np.sqrt(np.mean(framed**2, axis=1)), 1e-8))
    audible = rms_db > SILENCE_DBFS
    frame_indices = np.clip((pitch.xs() / FRAME_SECONDS).astype(int), 0, len(audible) - 1)
    voiced = f0[(f0 > 0) & audible[frame_indices]]
    indices = np.flatnonzero(audible)
    pauses = []
    if len(indices):
        bounded = audible[indices[0] : indices[-1] + 1]
        edges = np.diff(np.r_[True, bounded, True].astype(int))
        pauses = ((np.flatnonzero(edges == 1) - np.flatnonzero(edges == -1)) * FRAME_SECONDS).tolist()
    speech_pitch_frames = (frame_indices >= indices[0]) & (frame_indices <= indices[-1]) if len(indices) else []
    return {
        "duration_s": len(samples) / rate,
        "leading_silence_s": float(indices[0] * FRAME_SECONDS) if len(indices) else None,
        "trailing_silence_s": float((len(audible) - 1 - indices[-1]) * FRAME_SECONDS) if len(indices) else None,
        "active_s": float(audible.sum() * FRAME_SECONDS),
        "internal_pauses_s": [round(pause, 3) for pause in pauses if pause >= 0.15],
        "f0_median_hz": float(np.median(voiced)) if len(voiced) else None,
        "f0_span_semitones": float(12 * np.log2(np.percentile(voiced, 90) / np.percentile(voiced, 10)))
        if len(voiced)
        else None,
        "voiced_fraction_in_speech_span": len(voiced) / int(np.sum(speech_pitch_frames))
        if np.any(speech_pitch_frames)
        else 0,
        "energy_span_db": float(np.ptp(np.percentile(rms_db[audible], [10, 90]))) if len(indices) else None,
        "clipped_fraction": float(np.mean(np.abs(samples) >= 32767 / 32768)),
        "pitch_method": f"Praat {praat.PRAAT_VERSION} raw autocorrelation; {PITCH_FLOOR}–{PITCH_CEILING} Hz",
    }


def flatten_pitch(pcm: bytes) -> bytes:
    praat = importlib.import_module("parselmouth")
    call = importlib.import_module("parselmouth.praat").call
    sound = praat.Sound(np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768, RATE)
    manipulation = call(sound, "To Manipulation", FRAME_SECONDS, PITCH_FLOOR, PITCH_CEILING)
    tier = call(manipulation, "Extract pitch tier")
    median = acoustics(pcm, RATE)["f0_median_hz"]
    if median is None:
        raise ValueError("Control needs voiced speech")
    call(tier, "Formula", str(median))
    call([tier, manipulation], "Replace pitch tier")
    output = call(manipulation, "Get resynthesis (overlap-add)")
    return np.clip(np.rint(output.values[0] * 32768), -32768, 32767).astype("<i2").tobytes()


def speech_excerpt(pcm: bytes, rate: int) -> tuple[bytes, float, float]:
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.int32)
    indices = np.flatnonzero(np.abs(samples) > 184)
    if not len(indices):
        return pcm, 0.0, len(samples) / rate
    first = max(0, indices[0] - rate // 4)
    last = min(len(samples), indices[-1] + rate // 4 + 1)
    return pcm[first * 2 : last * 2], first / rate, last / rate


def wav_bytes(pcm: bytes, rate: int) -> bytes:
    return to_wav(pcm, 1, rate)
