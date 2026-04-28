"""Collect phone-degraded audio for transcription benchmarking.

Makes real Twilio calls where one AI assistant speaks test phrases and
another receives them.  The inbound side records the audio, which has been
through real phone-line degradation (mulaw 8kHz, packet loss, network jitter).

After all calls complete the script downloads the recordings as MP3 files
into a local directory.  These files can then be fed into the transcription
benchmark:

    python -m tests.manual.bench_transcription_models --audio-dir ./real_audio

How it works:
  1. Creates a "Receiver" assistant — minimal, just records and says goodbye.
  2. Creates a "Speaker" assistant per phrase batch — reads test phrases aloud.
  3. Dials Receiver's number from Speaker.  Receiver records.
  4. After call ends, downloads the inbound recording.

Usage:
    cd backend && uv run python -m tests.manual.collect_real_audio

    # Custom output directory
    cd backend && uv run python -m tests.manual.collect_real_audio --out ./my_audio

Requires a running server with Twilio configured (make up).
"""

import argparse
import sys
import time
from pathlib import Path

import httpx
from _helper import (
    assign_phone_to_assistant,
    check_server,
    find_inbound_call,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
)

API_BASE_URL = "http://localhost:8000"

# Import test phrases from the benchmark module.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from tests.manual.bench_transcription_models import TEST_PHRASES

# Group phrases into batches to reduce the number of calls.
# Each call handles one batch.  Keep batches small so calls stay short.
BATCH_SIZE = 6

# The assistant that receives the call — just listens and records.
RECEIVER_CONFIG = {
    "description": "Audio collection receiver — records incoming audio",
    "system_prompt": (
        "You are a test receiver on a phone call. "
        "The caller will read a series of test phrases to you. "
        "After each phrase, respond with just 'Дальше' (next). "
        "When the caller says they are done or says goodbye, say 'До свидания' and end the call."
    ),
    "llm_model": "gpt-realtime-1.5",
    "voice": "shimmer",
    "language": "ru",
    "temperature": 0.6,
    "vad_mode": "medium",
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 300,
    "first_message": "Готов. Начинайте, пожалуйста.",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается.",
}


def _build_speaker_prompt(phrases: list[dict]) -> str:
    """Build a speaker prompt that reads the given phrases aloud."""
    lines = []
    for i, p in enumerate(phrases, 1):
        lang_hint = "in Russian" if p["language"] == "ru" else "in English"
        lines.append(f'{i}. Say exactly ({lang_hint}): "{p["text"]}"')

    return f"""\
You are a test speaker on a phone call.  Your ONLY job is to read test
phrases aloud, exactly as written below.  Wait for the receiver to say
"Дальше" (next) after each phrase before continuing to the next.

Read each phrase clearly and naturally.  Do NOT paraphrase, translate, or
add anything.  Read the exact text including any non-English words or numbers.

Phrases to read:
{chr(10).join(lines)}

After the last phrase, say "Это всё, до свидания" and call the
end_call tool immediately."""


def _build_speaker_config(phrases: list[dict]) -> dict:
    """Build assistant config for a speaker batch."""
    # Detect dominant language in this batch.
    ru_count = sum(1 for p in phrases if p["language"] == "ru")
    lang = "ru" if ru_count > len(phrases) / 2 else "en"

    return {
        "description": "Audio collection speaker — reads test phrases",
        "system_prompt": _build_speaker_prompt(phrases),
        "llm_model": "gpt-realtime-1.5",
        "voice": "echo",
        "language": lang,
        "temperature": 0.6,
        "vad_mode": "medium",
        "silence_timeout_seconds": 30,
        "max_duration_seconds": 300,
        "first_message_mode": "user-speaks-first",
        "enabled_builtin_tools": [],
        "recording_enabled": False,
        "recording_consent_message": None,
    }


def download_recording(auth_headers: dict, call_id: str, output_path: Path) -> bool:
    """Download call recording MP3 to a local file."""
    try:
        response = httpx.get(
            f"{API_BASE_URL}/api/calls/{call_id}/recording",
            headers=auth_headers,
            timeout=10,
        )
        if response.status_code != 200:
            print(f"  No recording available for {call_id}: {response.status_code}")
            return False

        url = response.json().get("url")
        if not url:
            print(f"  No recording URL for {call_id}")
            return False

        # The API returns a relative /storage/... path (Caddy proxies to MinIO).
        # For local dev, rewrite to hit MinIO directly on port 9000.
        if url.startswith("/storage/"):
            url = url.replace("/storage/", "http://localhost:9000/", 1)

        # Download the actual MP3 file.
        mp3_response = httpx.get(url, timeout=30, follow_redirects=True)
        if mp3_response.status_code != 200:
            print(f"  Failed to download MP3: {mp3_response.status_code}")
            return False

        output_path.write_bytes(mp3_response.content)
        size_kb = len(mp3_response.content) / 1024
        print(f"  Downloaded: {output_path.name} ({size_kb:.1f} KB)")
        return True

    except Exception as e:
        print(f"  Error downloading recording: {e}")
        return False


def collect_batch(
    auth_headers: dict,
    batch_num: int,
    phrases: list[dict],
    receiver_id: str,
    phone_number: str,
    output_dir: Path,
) -> list[Path]:
    """Run one call batch and download the recording."""
    print(f"\n{'=' * 60}")
    print(f"Batch {batch_num}: {len(phrases)} phrases")
    for p in phrases:
        print(f"  [{p['id']}] {p['text'][:60]}...")
    print(f"{'=' * 60}")

    # Create/update speaker assistant for this batch.
    speaker_config = _build_speaker_config(phrases)
    speaker_id = get_or_create_assistant_by_name(
        API_BASE_URL, auth_headers, f"Audio Speaker Batch {batch_num}", speaker_config
    )

    # Dial the receiver.
    print(f"\nDialing {phone_number}...")
    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": phone_number, "assistant_id": speaker_id},
            timeout=15,
        )
    except Exception as e:
        print(f"Failed to dial: {e}")
        return []

    if response.status_code != 200:
        print(f"Failed to queue call: {response.status_code} - {response.text}")
        return []

    outbound_id = response.json().get("call_id")
    print(f"Call queued: {outbound_id}")

    # Monitor the outbound call.
    def _on_msg(msg: dict) -> None:
        speaker_label = msg.get("speaker", "")
        text = msg.get("content", "")
        if speaker_label == "assistant":
            print(f"  Speaker:  {text}")
        elif speaker_label == "caller":
            print(f"  Receiver: {text}")
        elif speaker_label == "tool_call":
            print(f"  Tool:     {text}")

    success, _ = monitor_call(API_BASE_URL, auth_headers, outbound_id, timeout=300, on_message=_on_msg)

    if not success:
        print("Call did not complete successfully")
        return []

    # Wait for recording to be saved.
    print("\nWaiting for recording to be saved...")
    time.sleep(5)

    # Find the inbound call (that's where the recording is).
    auth_headers.refresh_if_needed()
    inbound_call = find_inbound_call(API_BASE_URL, auth_headers, outbound_id)

    if not inbound_call:
        print("Could not find inbound call leg")
        return []

    inbound_id = inbound_call["id"]
    print(f"Found inbound call: {inbound_id}")

    # Download the recording.
    # Name the file after the batch so we can map it back to phrases.
    phrase_ids = [p["id"] for p in phrases]
    filename = f"batch_{batch_num:02d}.mp3"
    output_path = output_dir / filename

    if download_recording(auth_headers, inbound_id, output_path):
        # Save a manifest mapping batch to phrase IDs.
        manifest_path = output_dir / f"batch_{batch_num:02d}.txt"
        manifest_path.write_text("\n".join(phrase_ids) + "\n")
        return [output_path]

    return []


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect phone-degraded audio for STT benchmarking")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--out",
        default="./real_audio",
        help="Output directory for recordings (default: ./real_audio)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help=f"Phrases per call (default: {BATCH_SIZE})",
    )
    args = parser.parse_args()

    output_dir = Path(args.out)
    output_dir.mkdir(parents=True, exist_ok=True)

    print("Phone Audio Collection for STT Benchmarking")
    print("=" * 60)
    print(f"  Phrases:    {len(TEST_PHRASES)}")
    print(f"  Batch size: {args.batch_size}")
    n_batches = (len(TEST_PHRASES) + args.batch_size - 1) // args.batch_size
    print(f"  Batches:    {n_batches} calls")
    print(f"  Output:     {output_dir.resolve()}")
    print()

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)

    # Create receiver assistant and assign phone number.
    print()
    receiver_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, "Audio Receiver", RECEIVER_CONFIG)
    _phone_id, phone_number, _prev = assign_phone_to_assistant(API_BASE_URL, auth_headers, receiver_id)

    # Split phrases into batches.
    batches = [TEST_PHRASES[i : i + args.batch_size] for i in range(0, len(TEST_PHRASES), args.batch_size)]

    # Run each batch.
    all_recordings: list[Path] = []
    for i, batch in enumerate(batches, 1):
        auth_headers.refresh_if_needed()
        recordings = collect_batch(auth_headers, i, batch, receiver_id, phone_number, output_dir)
        all_recordings.extend(recordings)

        # Brief pause between calls.
        if i < len(batches):
            print("\nWaiting 5s before next batch...")
            time.sleep(5)

    # Summary.
    print(f"\n{'=' * 60}")
    print("COLLECTION COMPLETE")
    print(f"{'=' * 60}")
    print(f"  Recordings saved: {len(all_recordings)}/{n_batches}")
    print(f"  Output directory: {output_dir.resolve()}")
    print()

    if all_recordings:
        print("Next step — run the benchmark with real audio:")
        print(f"  python -m tests.manual.bench_transcription_models --audio-dir {args.out}")
    else:
        print("No recordings collected. Check server logs for errors.")


if __name__ == "__main__":
    main()
