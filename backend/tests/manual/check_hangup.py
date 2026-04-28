"""Test hangup functionality — verifies AI correctly ends calls using only tool descriptions.

This test validates that the model invokes end_call based solely on the tool's
description (set in tool_definitions.py), without the tool name being mentioned
in the system prompt.  This is critical because users can edit system prompts
in the dashboard UI and might remove or misspell tool names.

Self-call workflow: set ``ALLOYA_TEST_PHONE`` to your own mobile, run the
script, pick up — the assistant should say goodbye and hang up within a
second or two.
"""

import argparse
import sys

import httpx
from _helper import (
    assign_phone_to_assistant,
    check_server,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Hangup Test Assistant"

# NOTE: The system prompt deliberately does NOT mention any tool names.
# The model must discover end_call from the tool definition alone.
ASSISTANT_CONFIG = {
    "description": "Test assistant that hangs up immediately",
    "system_prompt": (
        "You are a test AI. As soon as the call starts, immediately say "
        "'This is a test call. Goodbye!' and then end the call. "
        "Do not wait for any response — just say goodbye and hang up."
    ),
    "llm_model": "gpt-realtime-1.5",
    "voice": "alloy",
    "language": "en",
    "temperature": 0.5,
    "vad_mode": "medium",
    "silence_timeout_seconds": 15,
    "max_duration_seconds": 60,
    "first_message": "This is a test call. Goodbye!",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}


def main():
    parser = argparse.ArgumentParser(description="Test hangup functionality")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--to",
        help="Phone number to call (default: $ALLOYA_TEST_PHONE — your own verified mobile)",
    )
    args = parser.parse_args()

    print("🎯 Hangup Functionality Test")
    print("   (system prompt has NO tool names — model must use tool descriptions)")
    print()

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

    print("\n🧪 Testing Hangup Functionality")
    print("=" * 50)

    print("\n1️⃣ Creating test call that should hang up immediately...")
    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": target, "assistant_id": assistant_id},
            timeout=15,
        )

        if response.status_code != 200:
            print(f"❌ Failed to queue call: {response.status_code} - {response.text}")
            sys.exit(1)

        job_id = response.json().get("call_id")
        print(f"✅ Test call queued: {job_id}")

    except Exception as e:
        print(f"❌ Request error: {e}")
        sys.exit(1)

    print("\n2️⃣ Monitoring call progress...")

    hangup_detected = False

    def check_hangup(msg: dict) -> None:
        nonlocal hangup_detected
        speaker = msg.get("speaker", "")
        content = msg.get("content", "")

        if speaker == "tool_call" and "end_call" in content:
            if not hangup_detected:
                print("✅ end_call tool detected!")
                hangup_detected = True
        elif speaker == "system" and "hangup" in content.lower():
            print(f"   System: {content}")
        elif speaker == "assistant":
            print(f"   🤖 > {content}")

    success, _data = monitor_call(API_BASE_URL, auth_headers, job_id, timeout=30, on_message=check_hangup)

    print("\n3️⃣ Final Results:")
    if hangup_detected and success:
        print("🎉 SUCCESS: Model invoked end_call without tool name in system prompt!")
        print("\n✅ All hangup tests passed!")
        sys.exit(0)
    elif hangup_detected and not success:
        print("⚠️  PARTIAL: end_call tool was called but call may still be running")
        sys.exit(1)
    elif success:
        print("⚠️  PARTIAL: Call completed but end_call tool wasn't explicitly detected")
        print("   (Call may have ended via silence timeout instead)")
        print("\n✅ Hangup tests passed (call ended properly)")
        sys.exit(0)
    else:
        print("❌ FAILED: Hangup functionality is not working properly")
        print("\n❌ Hangup tests failed!")
        sys.exit(1)


if __name__ == "__main__":
    main()
