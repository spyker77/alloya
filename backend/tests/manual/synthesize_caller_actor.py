import argparse
import importlib
import os
import sys
from pathlib import Path

from src.config import CONFIG

from ._caller_actor import CORPUS, MODEL, OUTPUT_DIR, save_mp3, source_rate, synthesize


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
