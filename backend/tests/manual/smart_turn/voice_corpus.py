import argparse
import asyncio
import importlib
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from src.config import CONFIG
from tests.manual._caller_actor import Actor, source_args, synthesize
from tests.manual.smart_turn import _corpus as corpus
from tests.manual.smart_turn import _corpus_assets as assets
from tests.manual.smart_turn import _el_holdout as holdout
from tests.manual.smart_turn import _holdout_diagnostics as diagnostics

GEMINI = "gemini"
OPENAI = "openai"
ELEVENLABS = "elevenlabs"
DEFAULT_MODELS = {GEMINI: "gemini-3.8-flash-tts", OPENAI: "gpt-4o-mini-tts"}
DEFAULT_VOICES = {GEMINI: ("Kore", "Charon"), OPENAI: ("coral", "ash")}
CORPORA = {"fluent": corpus.UTTERANCES, "disfluent": corpus.DISFLUENT_UTTERANCES}
GEMINI_PACE_SECONDS = 6.5
GEMINI_QUOTA_WAIT_SECONDS = 65.0
OPENAI_SPEECH_URL = "https://api.openai.com/v1/audio/speech"
OPENAI_QUOTA_WAIT_SECONDS = 20.0
REQUEST_ATTEMPTS = 6
REQUEST_TIMEOUT_SECONDS = 60.0
NOTE = (
    "Russian caller on an ordinary phone call to a small business. Natural, unhurried everyday speech, no acting, "
    "no exaggeration; read the transcript exactly as spoken, including hesitations if the transcript has them."
)
GEMINI_STYLE = "natural, unhurried everyday phone speech, no acting"


def clip_name(index: int, voice: str) -> str:
    return f"{index:03d}{voice.lower()}.wav"


def speech_request(model: str, voice: str, text: str) -> dict:
    return {"model": model, "voice": voice, "input": text, "instructions": NOTE, "response_format": "wav"}


def write_wav_16k(payload: bytes, source_args: list[str], target: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *source_args,
            "-i",
            "pipe:0",
            "-ar",
            str(corpus.SAMPLE_RATE),
            "-ac",
            "1",
            str(target),
        ],
        input=payload,
        check=True,
    )


def with_quota_waits[T](
    attempt: Callable[[], T],
    quota_status: Callable[[Exception], int | None],
    wait_seconds: float,
) -> T:
    for _ in range(REQUEST_ATTEMPTS - 1):
        try:
            return attempt()
        except Exception as exc:
            if quota_status(exc) != httpx.codes.TOO_MANY_REQUESTS:
                raise
            print(f"  quota exhausted, waiting {wait_seconds:.0f} s", flush=True)
            time.sleep(wait_seconds)
    return attempt()


def gemini_status(exc: Exception) -> int | None:
    return getattr(exc, "code", None)


def openai_status(exc: Exception) -> int | None:
    return exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None


def gemini_synthesizer(model: str) -> Callable[[str, str, str], tuple[bytes, list[str]]]:
    key = CONFIG.GOOGLE_API_KEY
    if not key:
        sys.exit("GOOGLE_API_KEY is not set")
    client = importlib.import_module("google.genai").Client(api_key=key)

    def synthesize_line(label: str, voice: str, text: str) -> tuple[bytes, list[str]]:
        pcm, mime = with_quota_waits(
            lambda: synthesize(client, Actor(label, voice, GEMINI_STYLE, text), model),
            gemini_status,
            GEMINI_QUOTA_WAIT_SECONDS,
        )
        time.sleep(GEMINI_PACE_SECONDS)
        return pcm, source_args(mime)

    return synthesize_line


def openai_synthesizer(model: str) -> Callable[[str, str, str], tuple[bytes, list[str]]]:
    key = CONFIG.OPENAI_API_KEY
    if not key:
        sys.exit("OPENAI_API_KEY is not set")
    http = httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, headers={"Authorization": f"Bearer {key}"})

    def post(voice: str, text: str) -> bytes:
        response = http.post(OPENAI_SPEECH_URL, json=speech_request(model, voice, text))
        response.raise_for_status()
        return response.content

    def synthesize_line(label: str, voice: str, text: str) -> tuple[bytes, list[str]]:
        return with_quota_waits(lambda: post(voice, text), openai_status, OPENAI_QUOTA_WAIT_SECONDS), []

    return synthesize_line


def synthesize_corpus(
    synthesize_line: Callable[[str, str, str], tuple[bytes, list[str]]],
    lines: list[str],
    voices: tuple[str, ...],
    audio_dir: Path,
) -> int:
    audio_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for index, text in enumerate(lines):
        for voice in voices:
            target = audio_dir / clip_name(index, voice)
            if target.exists():
                continue
            payload, source_args = synthesize_line(f"{audio_dir.name}-{index}-{voice}", voice, text)
            write_wav_16k(payload, source_args, target)
            written += 1
            print(f"  {target.name}: {len(payload) / 1024:.0f} KiB", flush=True)
    return written


async def label_corpora(root: Path, engine: str) -> None:
    for name in CORPORA:
        clips = await corpus.build_or_load(root / f"{engine}-corpus-{name}", root / f"{engine}-audio" / name)
        complete = sum(1 for _, label in clips if label)
        print(f"{engine}-corpus-{name}: {len(clips)} clips, {complete} complete", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Voice the EOU corpus lines with a second synthesis engine, then label the clips like ru_corpus "
        "(SpeechKit STT word cuts). Output: <root>/<engine>-audio/{fluent,disfluent} and <root>/<engine>-corpus-*."
    )
    parser.add_argument("--engine", choices=(GEMINI, OPENAI, ELEVENLABS), required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--model", default=None, help=f"defaults: {DEFAULT_MODELS}")
    parser.add_argument("--voice", action="append", default=[], help=f"repeatable; defaults: {DEFAULT_VOICES}")
    parser.add_argument(
        "--phase",
        choices=(
            "freeze",
            "generate",
            "reuse",
            "verify",
            "variant",
            "archive",
            "diagnose",
            "settle",
            "screen",
            "prepare-conversations",
        ),
    )
    parser.add_argument("--diagnostic-mode", choices=tuple(diagnostics.DiagnosticMode), default=None)
    parser.add_argument("--eou-model", type=Path)
    parser.add_argument("--diagnostics", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--candidate", help="screen-only comma-separated rung thresholds")
    parser.add_argument("--score-cache", type=Path)
    parser.add_argument("--screen", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--stage", choices=tuple(holdout.CorpusStageEnum))
    parser.add_argument("--pilot", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--attempt")
    parser.add_argument("--condition", choices=assets.VARIANTS)
    args = parser.parse_args()
    if args.diagnostic_mode and (args.engine != ELEVENLABS or args.phase != "diagnose"):
        parser.error("--diagnostic-mode requires ElevenLabs diagnose phase")
    if any((args.diagnostics, args.output)) and args.phase not in ("screen", "prepare-conversations", "variant"):
        parser.error("Output/cache arguments require screen or prepare-conversations")
    if any((args.candidate, args.score_cache)) and args.phase != "screen":
        parser.error("Candidate/score cache requires screen")
    if args.screen and args.phase != "prepare-conversations":
        parser.error("--screen requires prepare-conversations")
    if any((args.plan, args.stage)) and (args.phase != "freeze" or not all((args.plan, args.stage))):
        parser.error("--plan and --stage require freeze and each other")
    if args.pilot and (args.phase != "freeze" or args.stage != holdout.CorpusStageEnum.EXPANSION):
        parser.error("--pilot requires expansion freeze")
    if args.backup and args.phase != "archive":
        parser.error("--backup requires archive")
    if args.cache and args.phase != "reuse":
        parser.error("--cache requires reuse")
    if any((args.attempt, args.condition)) and args.phase != "variant":
        parser.error("Attempt/condition requires variant")
    if args.engine == ELEVENLABS:
        if args.model or args.voice or not args.phase or (args.phase == "freeze" and not args.eou_model):
            parser.error("ElevenLabs requires --phase; freeze also requires --eou-model; model/voices are fixed")
        match args.phase:
            case "freeze":
                holdout.freeze(
                    args.root,
                    args.eou_model,
                    args.plan,
                    holdout.CorpusStageEnum(args.stage) if args.stage else None,
                    args.pilot,
                )
            case "generate":
                holdout.generate(args.root)
            case "reuse":
                if not args.cache:
                    parser.error("Reuse requires --cache")
                assets.reuse(args.root, args.cache)
            case "verify":
                if not asyncio.run(assets.verify(args.root)):
                    return 1
            case "variant":
                if not all((args.attempt, args.condition, args.output)):
                    parser.error("Variant requires --attempt, --condition and --output")
                assets.render_variant(args.root, args.attempt, args.condition, args.output)
            case "archive":
                if not args.backup:
                    parser.error("Archive requires --backup")
                assets.archive(args.root, args.backup)
            case "diagnose":
                mode = diagnostics.DiagnosticMode(args.diagnostic_mode or diagnostics.DiagnosticMode.LIVE)
                asyncio.run(diagnostics.diagnose(args.root, mode))
            case "settle":
                holdout.settle(args.root)
            case "screen":
                if not args.diagnostics or not args.output or not args.candidate:
                    parser.error("Screen requires --diagnostics, --output and --candidate")
                diagnostics.screen(
                    args.root,
                    args.diagnostics,
                    args.output,
                    tuple(float(value) for value in args.candidate.split(",")),
                    args.score_cache,
                )
            case "prepare-conversations":
                if not args.diagnostics or not args.screen or not args.output:
                    parser.error("Prepare-conversations requires --diagnostics, --screen and --output")
                diagnostics.prepare_conversations(args.root, args.diagnostics, args.screen, args.output)
            case _:
                raise ValueError("Unknown holdout phase")
        return 0
    if args.phase or args.eou_model:
        parser.error("Holdout phases apply only to ElevenLabs")
    model = args.model or DEFAULT_MODELS[args.engine]
    voices = tuple(args.voice) or DEFAULT_VOICES[args.engine]
    synthesize_line = gemini_synthesizer(model) if args.engine == GEMINI else openai_synthesizer(model)
    for name, lines in CORPORA.items():
        written = synthesize_corpus(synthesize_line, lines, voices, args.root / f"{args.engine}-audio" / name)
        print(f"{name}: {written} clips written with {model}", flush=True)
    asyncio.run(label_corpora(args.root, args.engine))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
