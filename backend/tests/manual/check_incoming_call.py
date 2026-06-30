import argparse
import json
import sys
import time
import uuid

import httpx

from src.config import CONFIG
from src.handlers.call_helpers.telephony.livekit_signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, compute_signature

from ._helper import (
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
    "system_prompt": "Ты — полезный ассистент. Поприветствуй позвонившего и проведи короткий разговор.",
    "llm_model": "speech-realtime-260528",
    "voice": "dasha",
    "language": "ru",
    "vad_mode": "medium",
    "silence_timeout_seconds": 15,
    "max_duration_seconds": 60,
    "first_message": "Здравствуйте! Спасибо за звонок. Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается в целях контроля качества.",
}


def _signed_headers(body: bytes) -> dict:
    ts = str(int(time.time()))
    return {
        "Content-Type": "application/json",
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: compute_signature(CONFIG.LIVEKIT_WEBHOOK_SECRET, ts, body),
    }


def test_incoming_call(auth_headers: dict) -> tuple[bool, str | None]:
    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, ASSISTANT_NAME, ASSISTANT_CONFIG)
    _, phone_number, _ = assign_phone_to_assistant(API_BASE_URL, auth_headers, assistant_id)
    print()

    # livekit-server POSTs this signed JSON when a SIP call lands; session_id = the LiveKit room name.
    session_id = f"lk-test-{uuid.uuid4().hex[:16]}"
    caller_number = "+79991234567"

    print("Testing LiveKit inbound webhook")
    print("-" * 60)
    print(f"From: {caller_number}")
    print(f"To: {phone_number}")
    print(f"session_id (room): {session_id}")
    print("-" * 60)

    body = json.dumps({"caller": caller_number, "called": phone_number, "session_id": session_id}).encode()

    print(f"POST {API_BASE_URL}/api/webhook/call/attach")
    print(f"Payload: {body.decode()}")
    print("-" * 60)

    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/webhook/call/attach",
            content=body,
            headers=_signed_headers(body),
            timeout=10,
        )
    except httpx.RequestError as e:
        print(f"✗ Request failed: {e}")
        return False, None

    print(f"Status Code: {response.status_code}")
    print(f"Response:\n{response.text}")
    print("-" * 60)

    if response.status_code == 401:
        print("✗ Rejected (401) — LIVEKIT_WEBHOOK_SECRET in .env must match the backend's.")
        return False, None
    if response.status_code != 200:
        print("✗ LiveKit inbound webhook failed (call rejected or no capacity).")
        return False, None

    data = response.json()
    call_id = data.get("call_id")
    print("✓ LiveKit inbound webhook successful!")
    print(f"  Call ID: {call_id}")
    print(f"  WebSocket URL: {data.get('ws_url')}")

    if call_id:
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

    return True, call_id


def main():
    parser = argparse.ArgumentParser(description="Test the LiveKit inbound webhook")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    args = parser.parse_args()

    print("📞 LiveKit Inbound Webhook Test")
    print("=" * 60)
    print("Simulates the bridge's signed POST to /api/webhook/call/attach")
    print()

    if not CONFIG.LIVEKIT_WEBHOOK_SECRET:
        print("✗ LIVEKIT_WEBHOOK_SECRET is unset — the backend fails closed (401). Set it in .env first.")
        sys.exit(1)

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)
    print()

    success, call_id = test_incoming_call(auth_headers)

    # Always clean up to release the phone slot.
    if call_id:
        cleanup_test_call(API_BASE_URL, auth_headers, call_id)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
