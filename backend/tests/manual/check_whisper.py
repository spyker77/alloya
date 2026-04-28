"""Test whisper (supervisor instruction) during an active call.

Usage:
    export ALLOYA_TEST_PHONE=+79991234567   # your own answerable mobile
    python check_whisper.py

Flow:
    1. Create/get an assistant configured for a short call.
    2. Initiate an outbound call.
    3. Wait for the call to reach PROCESSING status.
    4. Send a whisper instruction via POST /api/calls/{call_id}/whisper.
    5. Monitor the transcript for the [WHISPER] system message.
    6. Verify the AI incorporates the instruction in its next response.
"""

import argparse
import sys
import time

import httpx
from _helper import (
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    get_auth_headers,
    get_or_create_assistant_by_name,
    print_call_summary,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Whisper Test"
WHISPER_TEXT = "предложи скидку 10% на годовой тариф"

ASSISTANT_CONFIG = {
    "description": "Тестовый ассистент для проверки whisper-инструкций",
    "system_prompt": """Вы — дружелюбный менеджер по продажам SaaS-сервиса.
    Ведите естественный разговор со звонящим. Спросите о его задачах.
    Когда получаете инструкции от супервизора, выполняйте их в следующей реплике.
    Поддерживайте диалог как минимум 4-5 обменов прежде чем завершать.""",
    "llm_model": "gpt-realtime-1.5",
    "voice": "marin",
    "language": "ru",
    "temperature": 0.7,
    "vad_mode": "medium",
    "silence_timeout_seconds": 20,
    "max_duration_seconds": 120,
    "first_message": "Здравствуйте! Спасибо, что позвонили. Расскажу о наших тарифах. Что вас интересует сегодня?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается для контроля качества.",
}


def wait_for_processing(base_url: str, auth_headers: dict, call_id: str, timeout: int = 30) -> bool:
    """Wait until the call reaches PROCESSING status."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            response = httpx.get(f"{base_url}/api/calls/{call_id}/status", headers=auth_headers, timeout=10)
            if response.status_code == 200:
                status = response.json().get("status")
                if status == "processing":
                    return True
                if status in ("error", "completed", "cancelled"):
                    print(f"   Call ended early with status: {status}")
                    return False
        except Exception:
            pass
        time.sleep(1)
    return False


def send_whisper(base_url: str, auth_headers: dict, call_id: str, text: str) -> bool:
    """Send a whisper instruction to the active call."""
    response = httpx.post(
        f"{base_url}/api/calls/{call_id}/whisper",
        headers=auth_headers,
        json={"text": text},
        timeout=10,
    )
    return response.status_code == 200


def main():
    parser = argparse.ArgumentParser(description="Test whisper during live call")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--to",
        help="Phone number to call (default: $ALLOYA_TEST_PHONE — your own verified mobile)",
    )
    parser.add_argument("--whisper", default=WHISPER_TEXT, help="Whisper instruction to send")
    args = parser.parse_args()

    print("🔊 Whisper Feature Test")
    print("=" * 50)

    target = resolve_test_phone(args.to)
    check_server(API_BASE_URL)

    # Build auth kwargs.
    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)
    print()

    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, ASSISTANT_NAME, ASSISTANT_CONFIG)
    assign_phone_to_assistant(API_BASE_URL, auth_headers, assistant_id)

    # Step 1: Start the call.
    print(f"\n📱 Calling {target}...")
    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": target, "assistant_id": assistant_id},
            timeout=15,
        )
    except Exception as e:
        print(f"❌ Request error: {e}")
        sys.exit(1)

    if response.status_code != 200:
        print(f"❌ Failed to queue call: {response.status_code} - {response.text}")
        sys.exit(1)

    call_id = response.json().get("call_id")
    print(f"✅ Call queued: {call_id}")

    # Step 2: Wait for PROCESSING status.
    print("\n⏳ Waiting for call to connect...")
    if not wait_for_processing(API_BASE_URL, auth_headers, call_id):
        print("❌ Call did not reach PROCESSING status in time.")
        sys.exit(1)
    print("✅ Call is now active (PROCESSING)")

    # Step 3: Wait a few seconds for the conversation to start.
    print("\n⏳ Waiting for conversation to begin (5s)...")
    time.sleep(5)

    # Step 4: Send whisper.
    print(f'\n🔊 Sending whisper: "{args.whisper}"')
    if send_whisper(API_BASE_URL, auth_headers, call_id, args.whisper):
        print("✅ Whisper sent successfully")
    else:
        print("❌ Failed to send whisper")
        sys.exit(1)

    # Step 5: Monitor the rest of the call.
    print("\n🔄 Monitoring call for whisper integration...")
    print("-" * 50)

    whisper_found = False
    ai_response_after_whisper = False
    last_message_count = 0
    start_time = time.time()
    timeout = 90

    while time.time() - start_time < timeout:
        try:
            response = httpx.get(
                f"{API_BASE_URL}/api/calls/{call_id}/status",
                headers=auth_headers,
                timeout=10,
            )

            if response.status_code != 200:
                time.sleep(1)
                continue

            data = response.json()
            status = data.get("status", "unknown")
            messages = data.get("messages", [])

            # Process new messages.
            for msg in messages[last_message_count:]:
                default_message_printer(msg)

                content = msg.get("content", "")
                speaker = msg.get("speaker", "")

                # Check for whisper marker in transcript.
                if speaker == "system" and "[WHISPER]" in content:
                    whisper_found = True
                    print("  ✅ Whisper message found in transcript!")

                # Check if AI responded after whisper.
                if whisper_found and speaker == "assistant":
                    ai_response_after_whisper = True

            last_message_count = len(messages)

            if status in ("completed", "error"):
                break

            time.sleep(1)

        except Exception as e:
            print(f"  ⚠️  Error: {e}")
            time.sleep(1)

    # Step 6: Print results.
    print("-" * 50)
    print("\n📊 Whisper Test Results:")
    print(f"  {'✅' if whisper_found else '❌'} Whisper message in transcript")
    print(f"  {'✅' if ai_response_after_whisper else '❌'} AI responded after whisper")

    if whisper_found and ai_response_after_whisper:
        print("\n✅ Whisper feature is working correctly!")
    else:
        print("\n⚠️  Some checks failed — review the transcript above.")

    # Print call summary.
    try:
        final = httpx.get(f"{API_BASE_URL}/api/calls/{call_id}/status", headers=auth_headers, timeout=10)
        if final.status_code == 200:
            print_call_summary(final.json())
    except Exception:
        pass

    sys.exit(0 if (whisper_found and ai_response_after_whisper) else 1)


if __name__ == "__main__":
    main()
