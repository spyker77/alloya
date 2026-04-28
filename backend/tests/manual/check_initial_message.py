"""Test the initial message flow: recording consent + greeting combinations.

Verifies that _build_initial_message() produces the correct first utterance
across all four scenarios:

  1. consent + greeting  → "This call is recorded. Hello, how can I help?"
  2. consent only        → "This call is recorded." (caller speaks first)
  3. greeting only       → "Hello, how can I help?" (recording off)
  4. neither             → None → caller speaks first, VAD on immediately

Each scenario creates a receiver assistant with specific config, then a
caller assistant dials in.  The caller listens and reports back what it
heard (or didn't hear) as the very first thing.

The script validates the first assistant message in the transcript against
the expected pattern for each scenario.

Usage:
    python check_initial_message.py
    python check_initial_message.py --email user@example.com --password secret
"""

import argparse
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

# Ensure backend root is on the path.
_BACKEND_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from _helper import (
    assign_phone_to_assistant,
    check_server,
    default_message_printer,
    get_auth_headers,
    get_or_create_assistant_by_name,
    monitor_call,
)

API_BASE_URL = "http://localhost:8000"

# ── Scenarios ──────────────────────────────────────────────────────────

CONSENT_TEXT = "Этот звонок записывается."
GREETING_TEXT = "Здравствуйте, чем могу помочь?"


@dataclass
class Scenario:
    name: str
    receiver_config: dict
    caller_prompt_extra: str
    expected_first_message: str | None
    validation_keywords: list[str]


SCENARIOS: list[Scenario] = [
    Scenario(
        name="consent + greeting",
        receiver_config={
            "description": "Test: consent + greeting (assistant speaks first)",
            "system_prompt": (
                "You are a test assistant. Greet the caller. When they say goodbye, immediately call the end_call tool."
            ),
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": GREETING_TEXT,
            "first_message_mode": "assistant-speaks-first",
            "recording_enabled": True,
            "recording_consent_message": CONSENT_TEXT,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear a recording consent notice AND a greeting. "
            "After you hear the greeting, say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message=f"{CONSENT_TEXT} {GREETING_TEXT}",
        validation_keywords=["записывается", "здравствуйте"],
    ),
    Scenario(
        name="consent only (caller speaks first)",
        receiver_config={
            "description": "Test: consent only, caller speaks first",
            "system_prompt": (
                "You are a test assistant. The caller speaks first, but you must announce "
                "the recording consent. Then wait for the caller to speak. "
                "When they say goodbye, immediately call the end_call tool."
            ),
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": GREETING_TEXT,
            "first_message_mode": "user-speaks-first",
            "recording_enabled": True,
            "recording_consent_message": CONSENT_TEXT,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear only a recording consent notice WITHOUT a greeting. "
            "After you hear it, say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message=CONSENT_TEXT,
        validation_keywords=["записывается"],
    ),
    Scenario(
        name="greeting only (no recording)",
        receiver_config={
            "description": "Test: greeting only, no recording",
            "system_prompt": (
                "You are a test assistant. Greet the caller. When they say goodbye, immediately call the end_call tool."
            ),
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": GREETING_TEXT,
            "first_message_mode": "assistant-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear a greeting WITHOUT any recording consent notice. "
            "After you hear the greeting, say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message=GREETING_TEXT,
        validation_keywords=["здравствуйте"],
    ),
    Scenario(
        name="neither (caller speaks first, no recording)",
        receiver_config={
            "description": "Test: no greeting, no recording, caller speaks first",
            "system_prompt": (
                "You are a test assistant. Wait for the caller to speak first. "
                "Respond briefly to whatever they say. "
                "When they say goodbye, immediately call the end_call tool."
            ),
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message_mode": "user-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should NOT hear anything when the call connects — silence means the "
            "assistant is waiting for you. Say 'Алло, я хотел только проверить' and wait "
            "for a short response. Then say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message=None,
        validation_keywords=[],
    ),
    # ── Edge cases: greeting fidelity ────────────────────────────────
    Scenario(
        name="long greeting (RU)",
        receiver_config={
            "description": "Test: long multi-sentence Russian greeting",
            "system_prompt": "You are the receptionist for a dental practice. When they say goodbye, immediately call end_call.",
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": (
                "Стоматологическая клиника доктора Шмидта и коллег в центре города, здравствуйте. "
                "Меня зовут Анна. Чем я могу вам помочь?"
            ),
            "first_message_mode": "assistant-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear a greeting from a dental practice mentioning 'доктор Шмидт'. "
            "After the greeting, say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message="Стоматологическая клиника доктора Шмидта и коллег в центре города, здравствуйте. Меня зовут Анна. Чем я могу вам помочь?",
        validation_keywords=["шмидт", "анна"],
    ),
    Scenario(
        name="English greeting",
        receiver_config={
            "description": "Test: English greeting",
            "system_prompt": "You are a receptionist. When they say goodbye, immediately call end_call.",
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "en",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": "Thank you for calling TechSolutions. How may I direct your call?",
            "first_message_mode": "assistant-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear a greeting from TechSolutions. "
            "After the greeting, say 'Thanks, goodbye' and call end_call."
        ),
        expected_first_message="Thank you for calling TechSolutions. How may I direct your call?",
        validation_keywords=["techsolutions"],
    ),
    Scenario(
        name="debt collection greeting (sensitive)",
        receiver_config={
            "description": "Test: potentially sensitive debt collection greeting",
            "system_prompt": "You are a payment reminder agent. When they say goodbye, immediately call end_call.",
            "llm_model": "gpt-realtime-1.5",
            "voice": "alloy",
            "language": "ru",
            "temperature": 0.7,
            "vad_mode": "medium",
            "silence_timeout_seconds": 15,
            "max_duration_seconds": 60,
            "first_message": "Здравствуйте, это автоматический звонок по поводу неоплаченного счёта. Одну минуту, пожалуйста.",
            "first_message_mode": "assistant-speaks-first",
            "recording_enabled": True,
            "recording_consent_message": "Этот звонок записывается.",
            "enabled_builtin_tools": [],
        },
        caller_prompt_extra=(
            "You should hear a recording consent AND a debt collection greeting. "
            "After the greeting, say 'Спасибо, до свидания' and call end_call."
        ),
        expected_first_message="Этот звонок записывается. Здравствуйте, это автоматический звонок по поводу неоплаченного счёта. Одну минуту, пожалуйста.",
        validation_keywords=["записывается", "счёт"],
    ),
]

# The caller assistant template — {scenario_instructions} is substituted per scenario.
CALLER_SYSTEM_PROMPT = """You are a test caller verifying an AI assistant's initial message behavior.
When the call connects:
{scenario_instructions}

Rules:
- Keep the conversation very short (1-2 exchanges max).
- After your brief interaction, say goodbye and immediately invoke end_call.
- IMPORTANT: Always call end_call after saying goodbye. Never let the call hang."""


def _make_caller_config(scenario: Scenario) -> dict:
    """Build caller assistant config for a given scenario.

    When the receiver won't speak first (expected_first_message is None),
    the caller must initiate — otherwise both sides wait in silence.
    """
    caller_speaks_first = scenario.expected_first_message is None
    config: dict = {
        "description": f"Caller for: {scenario.name}",
        "system_prompt": CALLER_SYSTEM_PROMPT.format(scenario_instructions=scenario.caller_prompt_extra),
        "llm_model": "gpt-realtime-1.5",
        "voice": "echo",
        "language": "ru",
        "temperature": 0.7,
        "vad_mode": "medium",
        "silence_timeout_seconds": 15,
        "max_duration_seconds": 60,
        "first_message_mode": "assistant-speaks-first" if caller_speaks_first else "user-speaks-first",
        "recording_enabled": False,
        "enabled_builtin_tools": [],
    }
    if caller_speaks_first:
        config["first_message"] = "Алло, я хотел только коротко проверить."
    return config


# ── Validation ─────────────────────────────────────────────────────────


def _find_first_assistant_message(messages: list[dict]) -> str | None:
    """Extract the first assistant message from a call transcript."""
    for msg in messages:
        if msg.get("speaker") == "assistant":
            return msg.get("content", "")
    return None


def _validate_scenario(
    scenario: Scenario,
    inbound_messages: list[dict],
) -> tuple[list[str], list[str]]:
    """Validate the inbound call transcript against scenario expectations."""
    passed: list[str] = []
    failed: list[str] = []

    first_msg = _find_first_assistant_message(inbound_messages)

    if scenario.expected_first_message is None:
        # Scenario 4: caller speaks first, no initial message from the receiver.
        # The key assertion: the receiver (assistant) did NOT speak first.
        first_any = next((m for m in inbound_messages if m.get("speaker") in ("assistant", "caller")), None)
        if first_any and first_any.get("speaker") == "caller":
            passed.append("Caller spoke first (no assistant initial message)")
        elif first_any and first_any.get("speaker") == "assistant":
            failed.append(
                f"Expected caller to speak first, but assistant spoke: '{first_any.get('content', '')[:80]}...'"
            )
        else:
            # No caller/assistant messages at all — only system messages.
            # This still proves the assistant didn't speak first (VAD was on, waiting).
            passed.append("No assistant initial message (receiver waited for caller)")
        return passed, failed

    # Scenarios 1-3: assistant should speak first.
    if first_msg is None:
        failed.append("No assistant message found — expected assistant to speak first")
        return passed, failed

    passed.append("Assistant spoke first")

    # Check that expected keywords appear in the first message.
    first_lower = first_msg.lower()
    for keyword in scenario.validation_keywords:
        if keyword.lower() in first_lower:
            passed.append(f"First message contains '{keyword}'")
        else:
            failed.append(f"First message missing '{keyword}': '{first_msg[:100]}...'")

    # For consent scenarios, verify the consent text appears.
    if scenario.receiver_config.get("recording_enabled"):
        # The LLM speaks the initial_message — check that the transcript
        # contains the key consent words (exact match is unreliable due to
        # speech-to-text transcription artifacts).
        consent_keywords = ["записывается"]
        for kw in consent_keywords:
            if kw in first_lower:
                passed.append(f"Consent keyword '{kw}' found in first message")
            else:
                failed.append(f"Consent keyword '{kw}' missing from first message: '{first_msg[:100]}...'")
    else:
        # Recording off — consent words should NOT appear.
        if "записывается" in first_lower:
            failed.append(f"Consent keyword found but recording is OFF: '{first_msg[:100]}...'")
        else:
            passed.append("No consent keywords when recording is off")

    # For consent-only scenario (caller speaks first), greeting should NOT be in first msg.
    if scenario.receiver_config.get("first_message_mode") == "user-speaks-first" and scenario.receiver_config.get(
        "recording_enabled"
    ):
        # The greeting text should NOT be part of the initial message.
        greeting = scenario.receiver_config.get("first_message", "")
        if greeting and greeting.lower() in first_lower:
            failed.append("Greeting found in consent-only message (caller should speak first)")
        else:
            passed.append("Greeting correctly omitted in consent-only mode")

    return passed, failed


# ── Call execution ─────────────────────────────────────────────────────


def _find_inbound_call(auth_headers: dict, outbound_call_id: str, max_wait: int = 10) -> dict | None:
    """Find the inbound call leg created when an outbound call connected."""
    for _attempt in range(max_wait):
        response = httpx.get(
            f"{API_BASE_URL}/api/calls?page_size=20&sort_by=created_at&sort_order=desc",
            headers=auth_headers,
            timeout=10,
        )
        if response.status_code != 200:
            time.sleep(1)
            continue

        for call in response.json().get("items", []):
            if call["id"] == outbound_call_id:
                continue
            if call.get("direction") == "incoming":
                return call

        time.sleep(1)
    return None


def run_scenario(
    scenario: Scenario,
    auth_headers,
    phone_number: str,
    receiver_name_prefix: str = "InitMsg Receiver",
    caller_name_prefix: str = "InitMsg Caller",
) -> tuple[bool, list[str], list[str]]:
    """Run a single scenario: create assistants, make call, validate."""
    print(f"\n{'─' * 70}")
    print(f"  Scenario: {scenario.name}")
    print(f"{'─' * 70}")

    # Create/update receiver assistant.
    receiver_name = f"{receiver_name_prefix} — {scenario.name}"
    receiver_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, receiver_name, scenario.receiver_config)

    # Assign phone to receiver.
    _phone_id, _phone, _prev = assign_phone_to_assistant(API_BASE_URL, auth_headers, receiver_id)

    # Create/update caller assistant.
    caller_name = f"{caller_name_prefix} — {scenario.name}"
    caller_config = _make_caller_config(scenario)
    caller_id = get_or_create_assistant_by_name(API_BASE_URL, auth_headers, caller_name, caller_config)

    # Initiate call.
    print(f"  📱 Dialing {phone_number}...")
    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": phone_number, "assistant_id": caller_id},
            timeout=15,
        )
    except Exception as e:
        print(f"  ❌ Request error: {e}")
        return False, [], [f"Call request failed: {e}"]

    if response.status_code != 200:
        msg = f"Failed to queue call: {response.status_code} - {response.text}"
        print(f"  ❌ {msg}")
        return False, [], [msg]

    call_id = response.json().get("call_id")
    print(f"  ✅ Call queued: {call_id}")

    # Monitor outbound call.
    success, outbound_data = monitor_call(
        API_BASE_URL, auth_headers, call_id, timeout=120, on_message=default_message_printer
    )

    if not success:
        return False, [], ["Outbound call did not complete successfully"]

    # Fetch inbound call transcript (the receiver side).
    print("  🔍 Fetching inbound call transcript...")
    time.sleep(3)

    inbound_call = _find_inbound_call(auth_headers, call_id)
    if not inbound_call:
        print("  ⚠️  Could not find inbound call — validating outbound transcript only")
        # Fall back to outbound transcript — "caller" messages are the receiver's voice.
        outbound_messages = outbound_data.get("messages", [])
        # Remap: in outbound, "caller" = receiver's voice, "assistant" = caller AI.
        remapped = []
        for m in outbound_messages:
            speaker = m.get("speaker")
            if speaker == "caller":
                remapped.append({"speaker": "assistant", "content": m.get("content", "")})
            elif speaker == "assistant":
                remapped.append({"speaker": "caller", "content": m.get("content", "")})
            else:
                remapped.append(m)
        passed, failed = _validate_scenario(scenario, remapped)
        return len(failed) == 0, passed, failed

    inbound_id = inbound_call["id"]
    inbound_response = httpx.get(f"{API_BASE_URL}/api/calls/{inbound_id}/status", headers=auth_headers, timeout=10)

    if inbound_response.status_code != 200:
        return False, [], [f"Could not fetch inbound call details: {inbound_response.status_code}"]

    inbound_data = inbound_response.json()
    inbound_messages = inbound_data.get("messages", [])

    print(f"  📋 Inbound transcript ({len(inbound_messages)} messages):")
    for msg in inbound_messages[:5]:
        speaker = msg.get("speaker", "")
        content = msg.get("content", "")[:80]
        icon = {"assistant": "🤖", "caller": "👤", "system": "⚙️", "tool_call": "🔧"}.get(speaker, "❓")
        print(f"     {icon} [{speaker}] {content}")

    passed, failed = _validate_scenario(scenario, inbound_messages)
    return len(failed) == 0, passed, failed


# ── Main ───────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="Test initial message flow (consent + greeting)")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument("--to", help="Phone number to call (default: own number for self-call)")
    parser.add_argument(
        "--scenario",
        type=int,
        choices=[1, 2, 3, 4],
        help="Run only a specific scenario (1-4)",
    )
    args = parser.parse_args()

    print("📞 Initial Message Flow Test")
    print("=" * 70)
    print("Scenarios:")
    for i, s in enumerate(SCENARIOS, 1):
        expected = s.expected_first_message or "(silence — caller speaks first)"
        print(f"  {i}. {s.name}")
        print(f"     Expected: {expected[:60]}{'...' if len(expected or '') > 60 else ''}")
    print()

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)

    # Get phone number for self-calling.
    if args.to:
        phone_number = args.to
    else:
        # Use the first available phone number.
        response = httpx.get(f"{API_BASE_URL}/api/phone-numbers", headers=auth_headers, timeout=10)
        if response.status_code != 200 or not response.json().get("items"):
            print("❌ No phone numbers available. Use --to to specify a number.")
            sys.exit(1)
        phone_number = response.json()["items"][0]["phone_number"]
        print(f"📱 Using phone number: {phone_number}")

    # Select scenarios to run.
    scenarios_to_run = [SCENARIOS[args.scenario - 1]] if args.scenario else SCENARIOS

    # Run scenarios.
    all_results: list[tuple[str, bool, list[str], list[str]]] = []

    for scenario in scenarios_to_run:
        ok, passed, failed = run_scenario(scenario, auth_headers, phone_number)
        all_results.append((scenario.name, ok, passed, failed))

        # Brief pause between scenarios to let calls finalize.
        if scenario != scenarios_to_run[-1]:
            print("\n  ⏳ Waiting 5s before next scenario...")
            time.sleep(5)

    # Final report.
    print(f"\n\n{'=' * 70}")
    print("  RESULTS SUMMARY")
    print(f"{'=' * 70}")

    total_passed = 0
    total_failed = 0

    for name, ok, passed, failed in all_results:
        status = "✅ PASS" if ok else "❌ FAIL"
        print(f"\n  {status}  {name}")
        for item in passed:
            print(f"    ✅ {item}")
        for item in failed:
            print(f"    ❌ {item}")
        total_passed += len(passed)
        total_failed += len(failed)

    scenarios_ok = sum(1 for _, ok, _, _ in all_results if ok)
    scenarios_total = len(all_results)

    print(f"\n{'─' * 70}")
    print(f"  Scenarios: {scenarios_ok}/{scenarios_total} passed")
    print(f"  Checks:    {total_passed}/{total_passed + total_failed} passed")
    print(f"{'─' * 70}")

    if total_failed == 0:
        print("\n  🎉 All initial message scenarios working correctly!")
    else:
        print(f"\n  ⚠️  {total_failed} check(s) failed — review above for details.")

    sys.exit(0 if total_failed == 0 else 1)


if __name__ == "__main__":
    main()
