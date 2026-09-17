import argparse
import asyncio
from pathlib import Path

from ._corpus import DISFLUENT_UTTERANCES, UTTERANCES, build_or_load, manifest_path


async def main() -> int:
    parser = argparse.ArgumentParser(description="Build the labelled Russian EOU corpus (TTS + word-boundary cuts)")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--audio-dir", type=Path, default=None, help="label real caller-only recordings instead of TTS")
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--disfluent", action="store_true", help="hesitations and self-repairs, scored separately")
    args = parser.parse_args()
    if args.rebuild and manifest_path(args.cache_dir).is_file():
        manifest_path(args.cache_dir).unlink()
    clips = await build_or_load(args.cache_dir, args.audio_dir, DISFLUENT_UTTERANCES if args.disfluent else UTTERANCES)
    complete = sum(1 for _, label in clips if label)
    print(f"\n{len(clips)} clips: {complete} complete / {len(clips) - complete} partial -> {args.cache_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
