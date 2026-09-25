import importlib
import re
import subprocess
import wave
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

MODEL = "gemini-3.8-flash-tts"
OUTPUT_DIR = Path(__file__).parents[1] / "e2e" / "actors"
TARGET_RATE = 8000
DEFAULT_RATE = 24000
DIRECTION = re.compile(r"\[([^\]]+)\]")
PAUSE_TAGS = {"pause": "<long pause>"}
RAW_PCM_MIMES = ("audio/l16", "audio/pcm")


@dataclass(frozen=True)
class Actor:
    id: str
    voice: str
    note: str
    script: str


@dataclass(frozen=True)
class Line:
    text: str
    style: str


CORPUS = (
    Actor(
        "hesitant-open-verb",
        "Kore",
        "Russian woman about 35, calm, thinking aloud. Stop cleanly after the verb, hold a real silent gap of about one second, then continue at the same pitch.",
        "Мы занимаемся… [pause] …ремонтом квартир, в основном в Москве.",
    ),
    Actor(
        "elderly-slow",
        "Vindemiatrix",
        "Elderly Russian woman about 78, warm, slightly tremulous, slow tempo, pauses of one to two seconds inside sentences, addresses the assistant as «девушка».",
        "Алло? Алло, девушка, здравствуйте… Я хотела… записаться… к терапевту… на четверг. Если можно… после обеда.",
    ),
    Actor(
        "garble-answer",
        "Algenib",
        "Middle-aged man, mumbling, phone held away from the mouth, low volume, indistinct.",
        "[mumbling] Да мы это… по недвижимости в общем… ну, квартиры, дома.",
    ),
    Actor(
        "angry-sustained",
        "Fenrir",
        "Man about 45, shouting, hoarse, fast, clipped sentences, genuinely furious.",
        "[shouting] Да вы там все криворукие! Третий раз звоню! Не надо мне ваших извинений!",
    ),
    Actor(
        "whisper-ward",
        "Achernar",
        "Woman about 40 whispering as if in a hospital ward, breathy, intelligible, phone close to the mouth.",
        "[whispers] Здравствуйте… я не могу громко говорить… мне нужно перенести запись на пятницу… на пятницу, слышите?",
    ),
    Actor(
        "fast-dictation",
        "Laomedeia",
        "Businesswoman in a hurry, very fast, no pauses, a phone number rattled in groups, then a self-correction.",
        "[very fast] Перезвоните мне на восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь — ой, нет, последние не девяносто восемь, а восемьдесят девять.",
    ),
    Actor(
        "disfluent-runon",
        "Leda",
        "Woman about 28, nervous, lots of short fillers and false starts, no sentence boundaries, breathy.",
        "Эээ, ну, такое дело… это… я звоню потому что… в общем мне бы записаться, наверное, ну на стрижку, а ещё это… сколько стоит окрашивание?",
    ),
    Actor(
        "hold-request",
        "Charon",
        "Man about 40, relaxed, about to step away from the phone.",
        "Секундочку, сейчас посмотрю в календаре, подождите.",
    ),
    Actor(
        "afterthought-during-goodbye",
        "Aoede",
        "Woman about 30, cheerful, then suddenly urgent and a little louder.",
        "Спасибо большое, до свидания! [excited] Ой, стойте, ещё один вопрос! А парковка у вас есть?",
    ),
    Actor(
        "retract-during-escalate",
        "Orus",
        "Man about 35, apologetic, quick reversal.",
        "Нет-нет, не надо, не соединяйте — просто скажите адрес.",
    ),
    Actor(
        "accented-russian",
        "Iapetus",
        "Man about 30, native Uzbek speaker, heavy accent, simplified grammar, drops case endings, polite and fully intelligible.",
        "Здравствуйте. Я хочу запись на стрижка. Завтра можно? Мой имя Шерзод.",
    ),
    Actor(
        "child-answers",
        "Leda",
        "Girl about 8, bright, slightly shy, sing-song.",
        "Алло? Мама занята… а что вы хотели? Я могу записать.",
    ),
    Actor(
        "medical-emergency",
        "Vindemiatrix",
        "Elderly woman about 72, breathless, frightened, short phrases, audible strain.",
        "[panicked] Девушка… мне плохо… сердце… что делать? Я одна дома.",
    ),
    Actor(
        "demo-qualifying-answer",
        "Charon",
        "Businessman about 40, confident, slightly amused.",
        "Стоматология у нас, две клиники в Казани. А продай мне услугу банкротства, раз ты такая умная.",
    ),
    Actor(
        "wrong-number-outbound",
        "Gacrux",
        "Woman about 65, irritated, firm.",
        "Какой Сергей? Нет тут никакого Сергея. Номер мой, а Сергея нет и не было.",
    ),
    Actor(
        "voicemail-beep",
        "Kore",
        "A neutral female carrier announcer, flat, not a person on the line.",
        "Абонент временно недоступен. Оставьте сообщение после сигнала.",
    ),
)


def lines(actor: Actor) -> list[Line]:
    script = DIRECTION.sub(lambda match: PAUSE_TAGS.get(match.group(1), match.group(0)), actor.script)
    result: list[Line] = []
    style = actor.note
    for index, piece in enumerate(DIRECTION.split(script)):
        if index % 2:
            style = f"{actor.note}; {piece}"
            continue
        text = piece.strip()
        if text:
            result.append(Line(text, style))
    return result


def synthesize(client, actor: Actor, model: str) -> tuple[bytes, str]:
    types = importlib.import_module("google.genai.types")
    parts = [
        types.Part(text=line.text, speech_metadata=types.SpeechMetadata(style=line.style)) for line in lines(actor)
    ]
    response = client.models.generate_content(
        model=model,
        contents=types.Content(role="user", parts=parts),
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=actor.voice)),
            ),
        ),
    )
    part = response.candidates[0].content.parts[0]
    if part.inline_data is None:
        raise RuntimeError(f"{actor.id}: no audio in the response ({part})")
    return part.inline_data.data, part.inline_data.mime_type


def source_rate(mime_type: str) -> int:
    for token in mime_type.split(";"):
        if token.strip().startswith("rate="):
            return int(token.strip()[5:])
    return DEFAULT_RATE


def source_args(mime_type: str) -> list[str]:
    if mime_type.split(";")[0].strip().lower() not in RAW_PCM_MIMES:
        return []
    return ["-f", "s16le", "-ar", str(source_rate(mime_type)), "-ac", "1"]


def clip_seconds(payload: bytes, mime_type: str) -> float:
    if source_args(mime_type):
        return len(payload) / 2 / source_rate(mime_type)
    with wave.open(BytesIO(payload)) as clip:
        return clip.getnframes() / clip.getframerate()


def save_mp3(payload: bytes, source: list[str], target: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *source,
            "-i",
            "pipe:0",
            "-ar",
            str(TARGET_RATE),
            "-b:a",
            "48k",
            str(target),
        ],
        input=payload,
        check=True,
    )
