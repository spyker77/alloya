import argparse
import sys

from ._helper import (
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
    print_call_summary,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Outbound Call Test"

ASSISTANT_CONFIG = {
    "description": "Test assistant for outbound call testing",
    "system_prompt": """Ты — тестовый ассистент для проверки исходящих звонков.
    Проведи очень короткий разговор (2-3 реплики), затем вежливо попрощайся и вызови инструмент end_call для завершения звонка.
    Будь дружелюбным, но кратким. После второй-третьей реплики обязательно завершай звонок.""",
    "llm_model": "speech-realtime-260528",
    "voice": "dasha",
    "language": "ru",
    "vad_mode": "medium",
    "silence_timeout_seconds": 15,
    "max_duration_seconds": 60,
    "first_message": "Здравствуйте! Это короткий тестовый звонок. Как ваши дела?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается в целях контроля качества.",
}


def main():
    parser = argparse.ArgumentParser(description="Test outbound calls")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--to",
        help="Phone number to call (default: $ALLOYA_TEST_PHONE — your own verified mobile)",
    )
    parser.add_argument("--model", help="LLM model override (default: speech-realtime-260528)")
    parser.add_argument("--voice", help="Voice override (default: dasha)")
    parser.add_argument("--language", help="Language override (default: ru)")
    args = parser.parse_args()

    target = resolve_test_phone(args.to)

    if args.model:
        ASSISTANT_CONFIG["llm_model"] = args.model
    if args.voice:
        ASSISTANT_CONFIG["voice"] = args.voice
    if args.language:
        ASSISTANT_CONFIG["language"] = args.language

    print("📞 Outbound Call Test")
    print(
        f"   Model: {ASSISTANT_CONFIG['llm_model']} | Voice: {ASSISTANT_CONFIG['voice']} | Lang: {ASSISTANT_CONFIG['language']}"
    )
    print("=" * 50)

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

    print(f"\n📱 Calling {target}...")
    import httpx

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

    job_id = response.json().get("call_id")
    print(f"✅ Call queued: {job_id}")

    print("\n🔄 Monitoring call progress...")
    print("-" * 50)

    success, data = monitor_call(API_BASE_URL, auth_headers, job_id, timeout=120, on_message=default_message_printer)

    if success:
        print("-" * 50)
        print("✅ Call completed successfully!")
        print_call_summary(data)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
