import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np

from src.infrastructure.speechkit import get_ai_studio, synthesize_injected_line
from tests.manual._speechkit_probe import to_wav

from ._audio import decode_to_16k

SAMPLE_RATE = 16000
TTS_TIMEOUT_SECONDS = 30.0
STT_TIMEOUT_SECONDS = 120.0
MIN_WORDS_FOR_CUTS = 4
MIN_PREFIX_MS = 700

BOUND_ENDINGS = frozenset(
    [
        "в",
        "во",
        "на",
        "за",
        "к",
        "ко",
        "с",
        "со",
        "из",
        "от",
        "до",
        "по",
        "у",
        "о",
        "об",
        "обо",
        "при",
        "про",
        "для",
        "над",
        "под",
        "перед",
        "между",
        "через",
        "без",
        "ради",
        "вокруг",
        "из-за",
        "и",
        "а",
        "но",
        "или",
        "либо",
        "что",
        "чтобы",
        "если",
        "когда",
        "пока",
        "потому",
        "поэтому",
        "хотя",
        "как",
        "чем",
        "зато",
        "однако",
        "тоже",
        "также",
        "не",
        "ни",
        "же",
        "бы",
        "ли",
        "очень",
        "самый",
        "самая",
        "самое",
        "более",
        "менее",
        "ещё",
        "уже",
        "только",
        "даже",
        "почти",
        "мой",
        "моя",
        "моё",
        "мои",
        "ваш",
        "ваша",
        "ваше",
        "ваши",
        "наш",
        "наша",
        "наше",
        "наши",
        "свой",
        "своя",
        "своё",
        "свои",
    ]
)

UTTERANCES = [
    "Здравствуйте, я хотел бы записаться на приём к терапевту на завтра утром",
    "Добрый день, подскажите пожалуйста, сколько стоит чистка зубов у вашего стоматолога",
    "Мне нужно перенести запись с пятницы на понедельник, если у вас есть свободное время",
    "Я записывалась на маникюр к Ольге, но не помню на какое именно время",
    "Скажите, а вы работаете в выходные, и до скольки открыты по субботам",
    "Хочу уточнить, принимаете ли вы оплату картой или только наличными на месте",
    "У меня болит зуб уже третий день, можно как-то попасть к врачу сегодня",
    "Подскажите адрес вашей клиники, я не могу найти вход со стороны улицы",
    "Меня зовут Анна Петрова, я звоню по поводу результатов анализов которые сдавала в среду",
    "Нужна консультация по поводу окрашивания волос, и сколько это примерно занимает времени",
    "Я бы хотел отменить свою запись на четверг, потому что уезжаю в командировку",
    "Вы делаете УЗИ брюшной полости, и нужно ли записываться заранее на эту процедуру",
    "Здравствуйте, а можно записать ребёнка к педиатру, ему пять лет",
    "Хотел спросить про абонемент на массаж, сколько сеансов в него входит",
    "Мне посоветовали вашего мастера по бровям, скажите пожалуйста когда к ней можно попасть",
    "Я оставлял заявку на сайте вчера вечером, но мне пока никто не перезвонил",
    "Уточните пожалуйста, сколько будет стоить приём вместе со всеми необходимыми анализами",
    "Можно записаться на стрижку и укладку в один день, желательно после шести вечера",
    "Скажите, у вас есть парковка рядом с центром, и она платная или бесплатная",
    "Я хочу записаться на процедуру, но сначала мне нужно понять есть ли противопоказания",
    "Добрый вечер, подскажите работает ли сегодня Мария, я обычно записываюсь только к ней",
    "У вас можно оформить справку для бассейна, и что для этого нужно принести",
    "Мне нужно записаться на повторный приём, врач сказал прийти через две недели",
    "Расскажите пожалуйста какие у вас есть варианты по чистке лица для чувствительной кожи",
]

DISFLUENT_UTTERANCES = [
    "Здравствуйте, я хотел бы записаться на... э-э... на приём к терапевту на завтра",
    "Добрый день, подскажите, сколько стоит... ну... чистка зубов у вашего стоматолога",
    "Мне нужно перенести запись с пятницы на... э-э... на понедельник, если можно",
    "Я записывалась на маникюр к... как её... к Ольге, но не помню на какое время",
    "Скажите, а вы работаете в... в выходные, и до скольки открыты по субботам",
    "Хочу уточнить, принимаете ли вы... э-э... оплату картой или только наличными",
    "У меня болит зуб уже... ну... третий день, можно попасть к врачу сегодня",
    "Подскажите адрес вашей... вашей клиники, я не могу найти вход с улицы",
    "Меня зовут Анна, я звоню по поводу... э-э... результатов анализов за среду",
    "Нужна консультация по поводу... ну как бы... окрашивания волос, сколько это стоит",
    "Я бы хотел отменить свою запись на... на четверг, потому что уезжаю",
    "Вы делаете УЗИ... э-э... брюшной полости, и нужно ли записываться заранее",
    "Здравствуйте, а можно записать ребёнка к... к педиатру, ему пять лет",
    "Хотел спросить про абонемент на... ну... на массаж, сколько сеансов входит",
    "Мне посоветовали вашего мастера по... по бровям, когда к ней можно попасть",
    "Я оставлял заявку на сайте... э-э... вчера вечером, но мне никто не перезвонил",
    "Уточните пожалуйста, сколько будет стоить... ну... приём вместе с анализами",
    "Можно записаться на стрижку и... и укладку в один день, после шести вечера",
    "Скажите, у вас есть парковка рядом с... э-э... с центром, она платная",
    "Я хочу записаться на процедуру, но сначала... ну... понять есть ли противопоказания",
    "Добрый вечер, подскажите работает ли сегодня... как её... Мария, я к ней хожу",
    "У вас можно оформить справку для... э-э... для бассейна, что нужно принести",
    "Мне нужно записаться на... на повторный приём, врач сказал через две недели",
    "Расскажите какие у вас есть варианты по... ну... по чистке лица для чувствительной кожи",
]

VOICES = [("sofia", "casual"), ("denis", "neutral"), ("irina", "formal"), ("vera", "casual")]


class HoldoutGroup(StrEnum):
    QUIET = "quiet_correction"
    UNFINISHED = "unfinished"
    HESITATION = "hesitation_repair"
    ENTITY = "names_numbers"
    TOPIC = "topic_change"


@dataclass(frozen=True)
class HoldoutCase:
    key: str
    group: HoldoutGroup
    text: str
    complete: bool
    prefixes: tuple[str, ...]


CALLER_HOLDOUT = (
    HoldoutCase("day", HoldoutGroup.QUIET, "Нет, не среда. Лучше в пятницу.", True, ()),
    HoldoutCase("delivery_only", HoldoutGroup.QUIET, "Тише скажу: нужна только доставка.", True, ()),
    HoldoutCase("quantity", HoldoutGroup.QUIET, "Не две коробки, одну, пожалуйста.", True, ()),
    HoldoutCase("surname_repair", HoldoutGroup.QUIET, "Фамилия не Лукина, а Лунёва.", True, ("Фамилия не Лукина, а",)),
    HoldoutCase("certificate", HoldoutGroup.UNFINISHED, "Мне нужна справка для...", False, ()),
    HoldoutCase("permission", HoldoutGroup.UNFINISHED, "Я хотела уточнить, можно ли...", False, ()),
    HoldoutCase("destination", HoldoutGroup.UNFINISHED, "Доставьте заказ туда, где...", False, ()),
    HoldoutCase("condition", HoldoutGroup.UNFINISHED, "Я согласен, но только если...", False, ()),
    HoldoutCase("next_name", HoldoutGroup.UNFINISHED, "Имя записали верно, а...", False, ()),
    HoldoutCase(
        "account", HoldoutGroup.HESITATION, "Ну... я насчёт счёта за прошлый месяц.", True, ("Ну... я насчёт",)
    ),
    HoldoutCase("window", HoldoutGroup.HESITATION, "Э-э... второе, нет, третье окно.", True, ()),
    HoldoutCase("cancel", HoldoutGroup.HESITATION, "Я бы... как это... отменить доставку.", True, ("Я бы",)),
    HoldoutCase("pickup_repair", HoldoutGroup.HESITATION, "Сначала самовывоз... хотя нет, курьер.", True, ()),
    HoldoutCase("address_hold", HoldoutGroup.HESITATION, "Секунду, я... ну... адрес посмотрю.", True, ()),
    HoldoutCase("unusual_name", HoldoutGroup.ENTITY, "Меня зовут Евдокия Лунёва.", True, ()),
    HoldoutCase("order_letter", HoldoutGroup.ENTITY, "Заказ сорок два, буква жэ.", True, ()),
    HoldoutCase("code", HoldoutGroup.ENTITY, "Код: ноль восемь, семь ноль.", True, ()),
    HoldoutCase("building", HoldoutGroup.ENTITY, "Дом семнадцать, корпус два.", True, ()),
    HoldoutCase("digit_repair", HoldoutGroup.ENTITY, "Не восемь ноль, а семь ноль.", True, ("Не восемь ноль, а",)),
    HoldoutCase(
        "reserved_phone",
        HoldoutGroup.ENTITY,
        "Телефон: восемь, ноль ноль ноль, сто один, двадцать, тридцать.",
        True,
        (),
    ),
    HoldoutCase("receipt", HoldoutGroup.TOPIC, "Теперь другой вопрос: где получить чек?", True, ()),
    HoldoutCase("invoice_later", HoldoutGroup.TOPIC, "Про счёт потом. Сейчас нужна доставка.", True, ()),
    HoldoutCase("price_return", HoldoutGroup.TOPIC, "Вернёмся к цене: сколько за две штуки?", True, ("Вернёмся к",)),
    HoldoutCase("keep_order", HoldoutGroup.TOPIC, "Заказ отменять не надо. Как его забрать?", True, ()),
)


def stt_handle():
    return get_ai_studio().speechkit.speech_to_text(
        audio_format="wav",
        language_codes=["ru-RU"],
        text_normalization=False,
    )


def spoken_words(result) -> list[tuple[str, float]]:
    words = []
    for channel in result.channels.values():
        for utterance in channel.utterances:
            for alternatives in utterance.finals:
                for alt in alternatives:
                    words.extend((word.text.strip(" ,.!?—-").lower(), word.timespan.end_time_ms) for word in alt.words)
    return sorted(words, key=lambda pair: pair[1])


async def transcribe_words(pcm_16k: bytes) -> list[tuple[str, float]]:
    result = await stt_handle().run(to_wav(pcm_16k, 1, SAMPLE_RATE), timeout=STT_TIMEOUT_SECONDS)
    return spoken_words(result)


def cut_at(audio: np.ndarray, end_ms: float) -> np.ndarray:
    return audio[: int(end_ms / 1000 * SAMPLE_RATE)]


def cut_clips(audio: np.ndarray, words: list[tuple[str, float]]) -> list[tuple[np.ndarray, bool]]:
    if len(words) < MIN_WORDS_FOR_CUTS:
        return []
    clips = [(cut_at(audio, words[-1][1]), True)]
    for text, end_ms in words[:-1]:
        if end_ms >= MIN_PREFIX_MS and text in BOUND_ENDINGS:
            clips.append((cut_at(audio, end_ms), False))
    return clips


async def build_utterance(text: str, voice: str, role: str) -> list[tuple[np.ndarray, bool]]:
    pcm = await synthesize_injected_line(text, voice, role, SAMPLE_RATE, TTS_TIMEOUT_SECONDS)
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    return cut_clips(audio, await transcribe_words(pcm))


def manifest_path(cache_dir: Path) -> Path:
    return cache_dir / "manifest.json"


def load(cache_dir: Path) -> list[tuple[np.ndarray, bool]]:
    manifest = json.loads(manifest_path(cache_dir).read_text())
    return [(np.load(cache_dir / row["file"]), row["complete"]) for row in manifest]


def recordings(cache_dir: Path) -> list[str]:
    manifest = json.loads(manifest_path(cache_dir).read_text())
    return [row["file"].split("-")[0] for row in manifest]


async def build(cache_dir: Path, audio_dir: Path | None, lines: list[str]) -> list[tuple[np.ndarray, bool]]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    sources = (
        [(path.stem, decode_to_16k(path.read_bytes()), None) for path in sorted(audio_dir.iterdir())]
        if audio_dir
        else [(f"{i:03d}-{voice}", None, (text, voice, role)) for i, text in enumerate(lines) for voice, role in VOICES]
    )
    for label, recorded, synthetic in sources:
        if synthetic:
            text, voice, role = synthetic
            print(f"  {label}: {text[:56]}...", flush=True)
            clips = await build_utterance(text, voice, role)
        else:
            print(f"  {label}: recorded {len(recorded) / SAMPLE_RATE:.1f}s", flush=True)
            pcm = (np.clip(recorded, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            clips = cut_clips(recorded, await transcribe_words(pcm))
        if not clips:
            print("    skipped: fewer word boundaries than a cut needs", flush=True)
            continue
        for clip, complete in clips:
            digest = hashlib.sha256(clip.tobytes()).hexdigest()[:16]
            file = f"{label}-{'complete' if complete else 'partial'}-{digest}.npy"
            np.save(cache_dir / file, clip)
            manifest.append({"file": file, "complete": complete, "seconds": round(len(clip) / SAMPLE_RATE, 3)})
    manifest_path(cache_dir).write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return load(cache_dir)


async def build_or_load(
    cache_dir: Path,
    audio_dir: Path | None,
    lines: list[str] = UTTERANCES,
) -> list[tuple[np.ndarray, bool]]:
    if manifest_path(cache_dir).is_file():
        clips = load(cache_dir)
        print(f"Reusing {len(clips)} cached clips from {cache_dir}")
        return clips
    return await build(cache_dir, audio_dir, lines)
