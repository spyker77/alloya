"""Test knowledge base RAG during a live voice call (production-realistic).

Uses production-realistic system prompts that do NOT mention tool names.
The prompt assembler prepends Core Voice Rules and Available Capabilities
(including the search_knowledge tool description) — exactly as it would
in production.  This validates whether the tool description alone is
sufficient for the model to invoke search_knowledge when appropriate.

Two separate call legs are created:
- Outbound: "Restaurant Caller" assistant dials the restaurant's phone number
- Inbound: "Restaurant Assistant" (with linked knowledge) answers

The script monitors both legs and produces a per-turn report showing:
- Which turns triggered search_knowledge
- Which turns did NOT (potential missed lookups)
- Factual accuracy of answers (cross-checked against known knowledge)

Steps:
1. Upload restaurant_knowledge.md and wait for processing
2. Create "Restaurant Assistant" with a user-style prompt (no tool names)
3. Link document to assistant and assign phone number
4. Create a second assistant ("Restaurant Caller") that acts as a customer
5. Initiate outbound call where Caller asks knowledge-specific questions
6. Monitor outbound call for conversation progress
7. Find the inbound call and validate search_knowledge tool usage

Usage:
    python check_knowledge.py
    python check_knowledge.py --email demo@alloya.ru --password DemoPass0+
    python check_knowledge.py --to +79991234567   # explicit destination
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
    link_document_to_assistant,
    upload_knowledge_document,
    wait_for_processing,
)

API_BASE_URL = "http://localhost:8000"
DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"

# ---------------------------------------------------------------------------
# Assistant configs — production-realistic (no tool names in user prompts)
# ---------------------------------------------------------------------------

# The assistant that receives the call — has knowledge base linked.
# NOTE: This prompt intentionally avoids mentioning search_knowledge or any
# tool name.  The prompt assembler adds Core Voice Rules and Available
# Capabilities (which contain the tool description).  This mirrors what a
# real customer would configure in the dashboard.
RESTAURANT_ASSISTANT_NAME = "Restaurant Assistant"
RESTAURANT_ASSISTANT_CONFIG = {
    "description": "Test assistant for restaurant knowledge base (voice)",
    "system_prompt": (
        "You are a friendly phone assistant for the restaurant «Золотой олень», "
        "a traditional Russian restaurant in Moscow.\n\n"
        "Greet callers warmly and help them with questions about our menu, "
        "prices, opening hours, reservations, private events, catering, "
        "and how to find us.\n\n"
        "If you are not sure about something, look it up rather than guessing. "
        "Never invent prices, hours, or policies — only share information "
        "you have confirmed.\n\n"
        "Be concise and natural. This is a phone call, so keep it brief."
    ),
    "llm_model": "gpt-realtime-1.5",
    "voice": "alloy",
    "language": "ru",
    "temperature": 0.7,
    "vad_mode": "medium",
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 180,
    "first_message": "Ресторан «Золотой олень», здравствуйте! Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается в целях контроля качества.",
}

# The assistant that makes the call — acts as customer asking questions.
# The caller is a test script so it DOES mention end_call (it controls termination).
CALLER_ASSISTANT_NAME = "Restaurant Caller"
CALLER_ASSISTANT_CONFIG = {
    "description": "Test caller that asks knowledge-specific questions to restaurant",
    "system_prompt": (
        "You are a potential customer calling the restaurant «Золотой олень» "
        "in Moscow. You speak natural Russian.\n\n"
        "When the restaurant greets you, follow this conversation flow:\n"
        '1. Greet them back briefly, then ask: "Сколько стоит свиная рулька?"\n'
        "   Wait for the answer.\n"
        '2. Ask: "Вы работаете в субботу и до скольки?"\n'
        "   Wait for the answer.\n"
        '3. Ask: "Какие у вас условия отмены бронирования?"\n'
        "   Wait for the answer.\n"
        "4. Thank them and say goodbye. Then immediately call end_call.\n\n"
        "Rules:\n"
        "- Ask exactly these three questions, one at a time.\n"
        "- Wait for the full answer before asking the next.\n"
        "- Be polite, concise, and natural.\n"
        "- After the third answer, thank them and invoke end_call.\n"
        "- Do not ask more than three questions."
    ),
    "llm_model": "gpt-realtime-1.5",
    "voice": "echo",
    "language": "ru",
    "temperature": 0.7,
    "vad_mode": "medium",
    "silence_timeout_seconds": 30,
    "max_duration_seconds": 180,
    "first_message_mode": "user-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": True,
    "recording_consent_message": "Этот звонок записывается в целях контроля качества.",
}


# ---------------------------------------------------------------------------
# Monitoring
# ---------------------------------------------------------------------------


def monitor_knowledge_call(auth_headers: dict, outbound_job_id: str, timeout: int = 300) -> bool:
    """Monitor outbound call, then validate knowledge usage on the inbound leg."""
    print("\n🔄 Monitoring restaurant knowledge call...")
    print("-" * 80)
    print("💡 Caller AI asks questions → Restaurant AI (should) search knowledge → answers")
    print("   Restaurant prompt does NOT mention tool names — testing production behavior")
    print("-" * 80)

    last_message_count = 0
    start_time = time.time()
    outbound_data = None

    # Phase 1: Monitor the outbound call (caller side) for conversation progress.
    while time.time() - start_time < timeout:
        try:
            response = httpx.get(f"{API_BASE_URL}/api/calls/{outbound_job_id}/status", headers=auth_headers, timeout=10)

            if response.status_code != 200:
                print(f"❌ Failed to get status: {response.status_code}")
                return False

            data = response.json()
            status = data.get("status", "unknown")
            messages = data.get("messages", [])

            # Display new messages.
            # In the outbound call: assistant = caller AI, caller = restaurant AI.
            for msg in messages[last_message_count:]:
                speaker = msg.get("speaker", "")
                text = msg.get("content", "")

                if speaker == "assistant":
                    print(f"  👤 Customer:   {text}")
                elif speaker == "caller":
                    print(f"  🍽️  Restaurant: {text}")
                elif speaker == "system":
                    print(f"  ⚙️  System:     {text}")
                elif speaker == "tool_call":
                    print(f"  🔧 Tool:       {text}")

            last_message_count = len(messages)

            if status == "completed":
                print("-" * 80)
                print("✅ Outbound call completed!")
                outbound_data = data
                break
            elif status == "error":
                print("-" * 80)
                print(f"❌ Call failed: {data.get('error', 'Unknown error')}")
                return False
            elif status == "queued" and last_message_count == 0:
                print("  ⏳ Call is queued, waiting to connect...")

            time.sleep(1)

        except Exception as e:
            print(f"❌ Error: {e}")
            return False

    if outbound_data is None:
        print("❌ Timeout waiting for outbound call to complete")
        return False

    # Phase 2: Wait for the inbound call to finalize, then fetch its transcript.
    print("\n🔍 Fetching inbound call (restaurant side) for knowledge validation...")
    time.sleep(3)

    inbound_call = find_inbound_call(API_BASE_URL, auth_headers, outbound_job_id)

    if not inbound_call:
        print("❌ Could not find the inbound call leg")
        print("   The validation will use the outbound transcript only (no tool call visibility)")
        _print_summary(outbound_data, None)
        return False

    inbound_id = inbound_call["id"]
    print(f"   Found inbound call: {inbound_id}")

    # Fetch full inbound call status with messages.
    inbound_response = httpx.get(f"{API_BASE_URL}/api/calls/{inbound_id}/status", headers=auth_headers, timeout=10)

    if inbound_response.status_code != 200:
        print(f"⚠️  Could not fetch inbound call details: {inbound_response.status_code}")
        _print_summary(outbound_data, None)
        return False

    inbound_data = inbound_response.json()

    # Show per-turn tool call analysis for the inbound (restaurant) leg.
    _print_per_turn_analysis(inbound_data.get("messages", []))

    _print_summary(outbound_data, inbound_data)
    return True


# ---------------------------------------------------------------------------
# Per-turn analysis
# ---------------------------------------------------------------------------


def _print_per_turn_analysis(inbound_messages: list[dict]) -> None:
    """Show per-turn breakdown of tool usage on the restaurant (inbound) side.

    Groups messages into conversational turns (caller speaks → assistant
    responds, possibly with tool calls in between) to show which turns
    triggered search_knowledge and which did not.
    """
    print("\n  📋 Per-Turn Tool Usage (restaurant side):")
    print(f"  {'Turn':<6} {'Speaker':<12} {'Tool?':<18} {'Content (truncated)'}")
    print(f"  {'─' * 74}")

    turn = 0
    tool_in_current_turn = False

    for msg in inbound_messages:
        speaker = msg.get("speaker", "")
        content = msg.get("content", "")
        truncated = (content[:70] + "…") if len(content) > 70 else content

        if speaker == "caller":
            # New caller utterance starts a new turn.
            turn += 1
            tool_in_current_turn = False
            print(f"  {turn:<6} {'caller':<12} {'':18} {truncated}")

        elif speaker == "tool_call":
            is_knowledge = "search_knowledge" in content.lower()
            tool_label = "🔍 search_knowledge" if is_knowledge else f"🔧 {content.split('(')[0].strip()}"
            tool_in_current_turn = True
            print(f"  {'':<6} {'tool':<12} {tool_label:<18} {truncated}")

        elif speaker == "assistant":
            no_tool = "" if tool_in_current_turn else "⚠️  no tool"
            print(f"  {'':<6} {'assistant':<12} {no_tool:<18} {truncated}")

        elif speaker == "system":
            print(f"  {'':<6} {'system':<12} {'':18} {truncated}")

    print(f"  {'─' * 74}")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_knowledge_usage(
    outbound_messages: list[dict],
    inbound_messages: list[dict] | None,
) -> tuple[list[str], list[str]]:
    """Validate that knowledge base was actually used during the call."""
    # Outbound: assistant = caller, caller = restaurant voice.
    out_content = " ".join(m.get("content", "") for m in outbound_messages).lower()
    out_assistant = [m for m in outbound_messages if m.get("speaker") == "assistant"]
    out_caller = [m for m in outbound_messages if m.get("speaker") == "caller"]

    # Inbound: assistant = restaurant, tool_call = search_knowledge invocations.
    in_tool_msgs = []
    in_knowledge_calls = []
    if inbound_messages:
        in_tool_msgs = [m for m in inbound_messages if m.get("speaker") == "tool_call"]
        in_knowledge_calls = [m for m in in_tool_msgs if "search_knowledge" in m.get("content", "").lower()]

    expectations = [
        # --- Conversation structure (from outbound perspective) ---
        ("Customer asked questions", lambda: len(out_assistant) >= 2),
        ("Restaurant responded", lambda: len(out_caller) >= 2),
        (
            "Multi-turn dialogue occurred",
            lambda: len(out_assistant) >= 3 and len(out_caller) >= 3,
        ),
        # --- Knowledge tool usage (from inbound restaurant leg) ---
        # With production-realistic prompts (no forced "MUST use" in user prompt),
        # the model may or may not call search_knowledge.  We still check, but
        # the result tells us whether the tool description alone is sufficient.
        (
            "search_knowledge tool was invoked at least once",
            lambda: len(in_knowledge_calls) > 0,
        ),
        (
            "search_knowledge called for multiple questions",
            lambda: len(in_knowledge_calls) >= 2,
        ),
        # --- Answer accuracy (restaurant's spoken answers in outbound transcript) ---
        (
            "Pork knuckle price discussed",
            lambda: "рульк" in out_content and any(k in out_content for k in ["руб", "1490", "₽"]),
        ),
        (
            "Saturday hours mentioned (until 23:00)",
            lambda: any(k in out_content for k in ["23:00", "23 час", "двадцать три"]),
        ),
        (
            "Cancellation policy mentioned",
            lambda: any(k in out_content for k in ["24 час", "отмена", "отмены", "cancellation"]),
        ),
        # --- Proper call termination (from outbound side) ---
        (
            "Call properly terminated with end_call",
            lambda: any(
                "end_call" in m.get("content", "").lower() for m in outbound_messages if m.get("speaker") == "tool_call"
            ),
        ),
    ]

    passed, failed = [], []
    for name, check in expectations:
        try:
            (passed if check() else failed).append(name)
        except Exception:
            failed.append(name)

    return passed, failed


def _print_summary(outbound_data: dict, inbound_data: dict | None) -> None:
    """Print call summary with knowledge validation."""
    outbound_messages = outbound_data.get("messages", [])
    # In outbound: assistant = caller AI, caller = restaurant audio.
    customer_turns = sum(1 for m in outbound_messages if m.get("speaker") == "assistant")
    restaurant_turns = sum(1 for m in outbound_messages if m.get("speaker") == "caller")

    inbound_messages = inbound_data.get("messages", []) if inbound_data else []
    in_tool_calls = [m for m in inbound_messages if m.get("speaker") == "tool_call"]
    in_knowledge_calls = [m for m in in_tool_calls if "search_knowledge" in m.get("content", "").lower()]

    # Count turns where the restaurant responded WITHOUT calling search_knowledge.
    turns_without_tool = _count_turns_without_tool(inbound_messages)

    print("\n📊 Call Summary:")
    print(f"  Duration:                {outbound_data.get('duration', 0)} seconds")
    print(f"  Customer turns:          {customer_turns}")
    print(f"  Restaurant turns:        {restaurant_turns}")
    print(f"  Tool calls (inbound):    {len(in_tool_calls)}")
    print(f"  Knowledge searches:      {len(in_knowledge_calls)}")
    print(f"  Turns without tool call: {turns_without_tool}")

    billed_cost = outbound_data.get("billed_cost")
    if billed_cost is not None:
        currency = outbound_data.get("currency", "EUR")
        print(f"  Billed (outbound):       {currency} {billed_cost:.4f}")

    passed, failed = _validate_knowledge_usage(outbound_messages, inbound_messages)

    print("\n🧪 Knowledge Validation:")
    for item in passed:
        print(f"  ✅ {item}")
    for item in failed:
        print(f"  ❌ {item}")

    total = len(passed) + len(failed)
    print(f"\n  Result: {len(passed)}/{total} checks passed")

    if not inbound_data:
        print("\n  ⚠️  Could not access inbound call — knowledge tool usage not verified")
    elif len(in_knowledge_calls) == 0:
        print("\n  ⚠️  WARNING: search_knowledge was NEVER called!")
        print("  The model answered from training data — the tool description may need")
        print("  stronger wording, or the user prompt should hint at looking things up.")
    elif turns_without_tool > 0:
        print(f"\n  ℹ️  {turns_without_tool} turn(s) answered without search_knowledge.")
        print("  This is expected for greetings/closings but a concern for factual questions.")
    elif len(failed) == 0:
        print("\n  🎉 Knowledge base is working correctly with production-realistic prompts!")


def _count_turns_without_tool(inbound_messages: list[dict]) -> int:
    """Count turns where the assistant responded after a caller question
    without calling any tool (ignoring greeting/closing turns)."""
    count = 0
    saw_caller = False
    saw_tool = False

    for msg in inbound_messages:
        speaker = msg.get("speaker", "")

        if speaker == "caller":
            # Start tracking a new turn.
            saw_caller = True
            saw_tool = False
        elif speaker == "tool_call":
            saw_tool = True
        elif speaker == "assistant" and saw_caller and not saw_tool:
            count += 1
            saw_caller = False

    return count


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Test knowledge base usage during voice calls (production-realistic prompts)"
    )
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument("--to", help="Phone number to call (default: self-call via own number)")
    args = parser.parse_args()

    print("📞 Knowledge Base Voice Call Test (Production-Realistic)")
    print("=" * 80)
    print("   Restaurant prompt does NOT mention tool names.")
    print("   Tool usage depends on prompt_assembler + tool description only.")
    print("=" * 80)

    if not DOC_PATH.exists():
        print(f"❌ Knowledge document not found: {DOC_PATH}")
        sys.exit(1)

    check_server(API_BASE_URL)

    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password

    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)
    print()

    # Step 1: Upload knowledge document.
    doc_id = upload_knowledge_document(API_BASE_URL, auth_headers, DOC_PATH)
    wait_for_processing(API_BASE_URL, auth_headers, doc_id)

    # Step 2: Create Restaurant Assistant (receives the call, has knowledge).
    print()
    restaurant_id = get_or_create_assistant_by_name(
        API_BASE_URL, auth_headers, RESTAURANT_ASSISTANT_NAME, RESTAURANT_ASSISTANT_CONFIG
    )
    link_document_to_assistant(API_BASE_URL, auth_headers, restaurant_id, doc_id)

    # Step 3: Assign the phone number to the restaurant assistant.
    _phone_id, phone, _prev_assistant = assign_phone_to_assistant(API_BASE_URL, auth_headers, restaurant_id)

    # Step 4: Create Caller Assistant (makes the call, asks questions).
    print()
    caller_id = get_or_create_assistant_by_name(
        API_BASE_URL, auth_headers, CALLER_ASSISTANT_NAME, CALLER_ASSISTANT_CONFIG
    )

    # Step 5: Initiate outbound call — caller calls the restaurant's phone number.
    target = args.to or phone
    print(f"\n📱 Initiating call to restaurant: {target}")
    print("💬 Caller AI will ask knowledge-specific questions...")

    try:
        response = httpx.post(
            f"{API_BASE_URL}/api/calls/dial",
            headers=auth_headers,
            json={"called_number": target, "assistant_id": caller_id},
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

    # Step 6: Monitor outbound call, then validate inbound knowledge usage.
    success = monitor_knowledge_call(auth_headers, job_id, timeout=300)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
