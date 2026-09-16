import argparse
import importlib
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from src.config import CONFIG

MODEL = "gemini-3.1-flash-tts-preview"
OUTPUT_DIR = Path(__file__).parents[1] / "e2e" / "actors"
TARGET_RATE = 8000
PREAMBLE = (
    "Synthesize the following as natural spoken Russian for a phone call. Director's notes, then the transcript.\n\n"
)


@dataclass(frozen=True)
class Actor:
    id: str
    voice: str
    note: str
    script: str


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


def synthesize(client, actor: Actor, model: str) -> tuple[bytes, str]:
    types = importlib.import_module("google.genai.types")
    response = client.models.generate_content(
        model=model,
        contents=f"{PREAMBLE}Director's notes: {actor.note}\n\nTranscript: {actor.script}",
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
    return 24000


def save_mp3(pcm: bytes, rate: int, target: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-ar",
            str(TARGET_RATE),
            "-b:a",
            "48k",
            str(target),
        ],
        input=pcm,
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Synthesize caller-side fixtures with the Gemini TTS caller actor into tests/e2e/actors. "
        "Run: uv run --project backend --with google-genai python backend/tests/manual/synthesize_caller_actor.py --only <id>"
    )
    parser.add_argument("--only", action="append", default=[], help="actor id to synthesize (repeatable); default: all")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        for actor in CORPUS:
            print(f"{actor.id:28s} {actor.voice:12s} {actor.script[:60]}")
        return 0
    key = CONFIG.GOOGLE_API_KEY or os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        print("GOOGLE_API_KEY is not set (backend .env or the environment)", file=sys.stderr)
        return 2
    client = importlib.import_module("google.genai").Client(api_key=key)
    chosen = [a for a in CORPUS if not args.only or a.id in args.only]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for actor in chosen:
        pcm, mime = synthesize(client, actor, MODEL)
        rate = source_rate(mime)
        target = OUTPUT_DIR / f"{actor.id}.mp3"
        save_mp3(pcm, rate, target)
        seconds = len(pcm) / 2 / rate
        print(
            f"{actor.id:28s} {actor.voice:12s} {mime:28s} {seconds:5.1f}s -> {target.relative_to(Path.cwd()) if target.is_relative_to(Path.cwd()) else target}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
