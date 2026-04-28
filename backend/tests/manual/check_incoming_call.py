"""Test incoming call webhook functionality.

Simulates Twilio's webhook by POSTing form-encoded data to /api/webhook/call/incoming.
This is the industry-standard webhook format that Twilio uses.
"""

import argparse
import re
import sys
import uuid

import httpx
from _helper import (
    assign_phone_to_assistant,
    check_server,
    cleanup_test_call,
    get_auth_headers,
    get_or_create_assistant_by_name,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Incoming Call Test"

ASSISTANT_CONFIG = {
    "description": "Test assistant for incoming call testing",
    "system_prompt": "You are a helpful assistant. Greet the caller and have a brief conversation.",
    "llm_model": "gpt-realtime-1.5",
    "voice": "alloy",
    "language": "en",
    "temperature": 0.7,
    "vad_mode": "medium",
    "silence_timeout_seconds": 15,
    "max_duration_seconds": 60,
    "first_message": "Hello! Thank you for calling. How can I help you?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "This call is being recorded for quality purposes.",
}


def test_incoming_call(auth_headers: dict) -> tuple[bool, str | None]:
    """Test incoming call webhook. Returns (success, call_sid)."""
    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, ASSISTANT_NAME, ASSISTANT_CONFIG)
    _, phone_number, _ = assign_phone_to_assistant(API_BASE_URL, auth_headers, assistant_id)
    print()

    # Simulate Twilio's webhook.
    call_sid = f"CA_TEST_{uuid.uuid4().hex[:16]}"
    caller_number = "+15559876543"

    print("Testing incoming call webhook")
    print("-" * 60)
    print(f"From: {caller_number}")
    print(f"To: {phone_number}")
    print(f"CallSid: {call_sid}")
    print("-" * 60)

    payload = {"From": caller_number, "To": phone_number, "CallSid": call_sid}

    print(f"POST {API_BASE_URL}/api/webhook/call/incoming")
    print(f"Payload: {payload}")
    print("-" * 60)

    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/webhook/call/incoming",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )

        print(f"Status Code: {response.status_code}")
        print(f"Response (TwiML):\n{response.text}")
        print("-" * 60)

        if response.status_code != 200:
            print("✗ Incoming call webhook failed!")
            return False, call_sid

        if "Hangup" in response.text:
            print("✗ Call was rejected (check phone number/assistant config)")
            return False, call_sid

        print("✓ Incoming call webhook successful!")

        # Extract WebSocket URL.
        websocket_match = re.search(r'<Stream url="([^"]+)"', response.text)
        if websocket_match:
            print(f"  WebSocket URL: {websocket_match.group(1)}")

            # Extract call_id.
            call_id_match = re.search(r"/call/([^/]+)/media-stream", websocket_match.group(1))
            if call_id_match:
                call_id = call_id_match.group(1)
                print(f"  Call ID: {call_id}")

                # Verify call status.
                print("\nChecking call status...")
                status_response = httpx.get(
                    f"{API_BASE_URL}/api/calls/{call_id}/status",
                    headers=auth_headers,
                    timeout=10,
                )

                if status_response.status_code == 200:
                    status_data = status_response.json()
                    print("✓ Call status retrieved:")
                    print(f"  Direction: {status_data.get('direction')}")
                    print(f"  Status: {status_data.get('status')}")
                    print(f"  Called Number: {status_data.get('called_number')}")
                    print(f"  Calling Number: {status_data.get('outgoing_number')}")
                else:
                    print(f"✗ Failed to retrieve call status: {status_response.status_code}")

        return True, call_sid

    except httpx.RequestError as e:
        print(f"✗ Request failed: {e}")
        return False, None


def main():
    parser = argparse.ArgumentParser(description="Test incoming call webhook")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    args = parser.parse_args()

    print("📞 Incoming Call Webhook Test")
    print("=" * 60)
    print("This test simulates Twilio's webhook to /api/webhook/call/incoming")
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

    success, call_sid = test_incoming_call(auth_headers)

    # Always clean up to release phone slot.
    if call_sid:
        cleanup_test_call(API_BASE_URL, call_sid)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
