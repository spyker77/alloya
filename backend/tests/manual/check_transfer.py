"""Test transfer call tool — verifies the AI can transfer calls using only tool descriptions.

This test validates that the model invokes transfer_call based solely on the
tool's description (set in tool_definitions.py), without the tool name being
mentioned in the system prompt.  This is critical because users can edit system
prompts in the dashboard UI and might remove or misspell tool names.

Self-call workflow: set ``ALLOYA_TEST_PHONE`` to your own mobile and
``ALLOYA_TEST_FORWARD_PHONE`` to a second answerable number (colleague,
second SIM, or your voicemail). Run the script, pick up on the first
number, and you should hear "transferring you now" before the leg flips
to the forward target.
"""

import argparse
import sys

import httpx
from _helper import (
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
    print_call_summary,
    resolve_test_forward_phone,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"

# NOTE: The system prompt deliberately does NOT mention any tool names.
# The model must discover transfer_call and end_call from tool definitions alone.
ASSISTANT_CONFIG = {
    "llm_model": "gpt-realtime-1.5",
    "voice": "alloy",
    "language": "en",
    "temperature": 0.5,
    "vad_mode": "medium",
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 120,
    "first_message_mode": "assistant-speaks-first",
    "role_type": "support_agent",
    "description": "Test assistant for verifying transfer functionality",
    "system_prompt": (
        "You are a support assistant. Your ONLY job in this test is to "
        "transfer the caller to a human agent.\n\n"
        "When the call connects, say: 'Hello! I understand you need to speak "
        "with a human agent. Let me transfer you right now.'\n\n"
        "Then IMMEDIATELY transfer the call. Do not wait for a response.\n\n"
        "After initiating the transfer, say 'Transferring you now, please hold.' "
        "and then end the call."
    ),
    "first_message": "Hello! I understand you need to speak with a human agent. Let me transfer you right now.",
    "enabled_builtin_tools": ["transfer"],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}


def main():
    parser = argparse.ArgumentParser(description="Test transfer call functionality")
    parser.add_argument("--email", help="User email for authentication (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--to",
        help="Phone number to call (default: $ALLOYA_TEST_PHONE — your own verified mobile)",
    )
    parser.add_argument(
        "--forward",
        help="Phone number to transfer to (default: $ALLOYA_TEST_FORWARD_PHONE — a second answerable number)",
    )
    args = parser.parse_args()

    target = resolve_test_phone(args.to)
    forward = resolve_test_forward_phone(args.forward)

    print("📞 Transfer Call Test")
    print("   (system prompt has NO tool names — model must use tool descriptions)")
    print("=" * 60)
    print(f"Calling: {target}")
    print(f"Transfer to: {forward}")
    print()

    check_server(API_BASE_URL)

    # Build auth kwargs.
    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)
    print()

    # Create assistant with transfer enabled and forward number configured.
    config = {**ASSISTANT_CONFIG, "forward_phone_number": forward}
    assistant_id = get_or_create_assistant_by_name(
        API_BASE_URL,
        auth_headers,
        "Transfer Test Assistant",
        config,
    )
    assign_phone_to_assistant(API_BASE_URL, auth_headers, assistant_id)

    print(f"\n📱 Calling {target}...")
    print(f"📲 Will transfer to {forward} when connected")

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
    print("-" * 60)
    print("💡 Answer the call and wait for the transfer to your forward number")
    print("-" * 60)

    success, data = monitor_call(
        API_BASE_URL,
        auth_headers,
        job_id,
        timeout=120,
        on_message=default_message_printer,
    )

    if success:
        print("-" * 60)
        print("✅ Call completed!")
        print_call_summary(data)

        # Check if transfer was attempted.
        messages = data.get("messages", [])
        transfer_tool_used = any(
            m.get("speaker") == "tool_call" and "transfer" in (m.get("content", "") or "").lower() for m in messages
        )
        transfer_mentioned = any("transfer" in (m.get("content", "") or "").lower() for m in messages)

        print("\n📋 Transfer Verification:")
        if transfer_tool_used:
            print("  ✅ transfer_call tool was invoked (without tool name in system prompt!)")
        elif transfer_mentioned:
            print("  ⚠️  Transfer was mentioned but tool invocation not detected in messages")
        else:
            print("  ❌ No transfer activity found in call log")

    else:
        print("-" * 60)
        print("❌ Call failed or timed out")
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
