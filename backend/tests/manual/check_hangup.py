import argparse
import sys

import httpx

from ._helper import (
    assign_phone_to_assistant,
    check_server,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Hangup Test Assistant"

# Unified architecture: the realtime model is NOT offered end_call — the control plane (a text classifier per
# caller turn) decides END when the CALLER signals they are done, then drives a spoken goodbye + hangup. So this
# is a CALLER-initiated close test: answer, chat briefly, then say a goodbye and let the assistant close.
ASSISTANT_CONFIG = {
    "description": "Single assistant — control-plane closing test",
    "system_prompt": (
        "Ты — дружелюбный ИИ-ассистент сервиса аллоя. Кратко отвечай на вопросы о сервисе. "
        "Когда собеседник прощается, тепло попрощайся в ответ."
    ),
    "llm_model": "speech-realtime-260528",
    "voice": "marina",
    "language": "ru",
    "vad_mode": "medium",
    "silence_timeout_seconds": 20,
    "max_duration_seconds": 120,
    "first_message": "Здравствуйте! Я ИИ-ассистент сервиса аллоя. Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Звонок записывается для контроля качества.",
}

# Substrings that must NEVER appear in a spoken/assistant transcript — a leaked control-flow tool name or tag
# (the <end_call/> class). Doubles as the transcript-cleanliness canary.
LEAK_MARKERS = ("end_call", "transfer_to_human", "transfer_to_assistant", "schedule_callback", "<end_call")


def main():
    parser = argparse.ArgumentParser(description="Control-plane closing test (single assistant, caller says goodbye)")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument("--to", help="Phone to call (default: $ALLOYA_TEST_PHONE — your own verified mobile)")
    args = parser.parse_args()

    print("🎯 Control-Plane Closing Test (single assistant)")
    print("   The model has NO end_call tool — the control plane must end the call when YOU say goodbye.")
    print()

    target = resolve_test_phone(args.to)
    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)
    print()

    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, ASSISTANT_NAME, ASSISTANT_CONFIG)
    assign_phone_to_assistant(API_BASE_URL, auth_headers, assistant_id)

    print("\n🧪 Testing Control-Plane Closing")
    print("=" * 50)
    print("📋 When you answer: have a short exchange, then SAY A GOODBYE, e.g.")
    print("   «спасибо, до свидания» or «я передумал, на этом всё, пока».")
    print("   Expected: the assistant says a goodbye and the call hangs up promptly (NOT after silence-timeout).")

    print("\n1️⃣ Placing the call...")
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
        print(f"✅ Call queued: {job_id}")
    except Exception as e:
        print(f"❌ Request error: {e}")
        sys.exit(1)

    print("\n2️⃣ Monitoring call...")

    leaked: list[str] = []
    assistant_turns = 0

    def on_message(msg: dict) -> None:
        nonlocal assistant_turns
        speaker = msg.get("speaker", "")
        content = msg.get("content", "") or ""
        if speaker == "assistant":
            assistant_turns += 1
            print(f"   🤖 > {content}")
            hits = [m for m in LEAK_MARKERS if m in content.lower()]
            if hits:
                leaked.append(content)
                print(f"   🚨 LEAK: assistant transcript contains {hits} — should be silent/structured!")
        elif speaker == "user":
            print(f"   🙂 < {content}")
        elif speaker == "system" and "hangup" in content.lower():
            print(f"   ⚙️  {content}")

    success, data = monitor_call(API_BASE_URL, auth_headers, job_id, timeout=90, on_message=on_message)
    end_reason = (data or {}).get("end_call_reason") if isinstance(data, dict) else None

    print("\n3️⃣ Results:")
    print(f"   call ended cleanly : {success}")
    print(f"   end reason         : {end_reason or '(unknown)'}")
    print(f"   assistant turns    : {assistant_turns}")
    print(f"   tool-name leaks    : {len(leaked)}")

    if leaked:
        print("\n❌ FAILED: control-flow tool name leaked into the spoken transcript.")
        sys.exit(1)
    if not success:
        print("\n❌ FAILED: call did not end cleanly (control plane never closed it).")
        sys.exit(1)
    if end_reason == "silence_timeout":
        print("\n⚠️  PARTIAL: call ended via SILENCE-TIMEOUT, not the control plane — the goodbye wasn't recognised.")
        sys.exit(1)
    print("\n✅ PASS: control plane closed the call gracefully, no tool-name leak.")
    sys.exit(0)


if __name__ == "__main__":
    main()
