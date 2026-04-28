"""Pre-flight check: confirm the workspace is wired for Voximplant outbound.

Run this before any of the four call-placing manual scripts (``check_call``,
``check_hangup``, ``check_transfer``, ``check_whisper``). It catches the
common misconfigurations that would otherwise surface as cryptic mid-call
failures:

  - No phone numbers in the workspace at all.
  - Only Twilio numbers are active (so ``/calls/dial`` would silently use
    Twilio even though we're trying to test Voximplant).
  - The Voximplant DID exists but is in a non-ACTIVE state (provisioning,
    suspended, failed).
  - Voice capability isn't enabled on the chosen DID.
  - The destination phone (``ALLOYA_TEST_PHONE``) isn't set.

Usage::

    export ALLOYA_TEST_PHONE=+79991234567
    uv run python tests/manual/check_voximplant_preflight.py

Exit codes:
  0 — workspace is ready for a Voximplant outbound test.
  1 — server unreachable, auth failed, or workspace has no phones.
  2 — environment misconfiguration (missing ``ALLOYA_TEST_PHONE``).
  3 — phones exist but Voximplant is not the provider that ``/calls/dial``
       would select. The script prints which phone *would* be picked and
       suggests a remediation.
"""

import argparse
import sys

import httpx
from _helper import (
    check_server,
    get_auth_headers,
    resolve_test_phone,
)

API_BASE_URL = "http://localhost:8000"

# Mirror of ``PhoneNumberService.get_available_phone_for_workspace`` —
# kept in sync manually because we deliberately don't expose the picker
# over the API (it's an internal detail of the dial flow). If the SQL
# filter there changes, this list has to change too. The current rule:
# ACTIVE status, any source except BYOC_FORWARDING (which is inbound-only).
EXCLUDED_SOURCES = {"byoc_forwarding"}
REQUIRED_STATUS = "active"
REQUIRED_PROVIDER = "voximplant"


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-flight check for Voximplant outbound testing")
    parser.add_argument("--email", help="User email (default: demo user)")
    parser.add_argument("--password", help="User password")
    parser.add_argument(
        "--to",
        help="Destination phone for self-call (default: $ALLOYA_TEST_PHONE)",
    )
    parser.add_argument(
        "--allow-twilio",
        action="store_true",
        help="Don't fail if Twilio would be selected — just warn (useful while we still keep Twilio working in parallel).",
    )
    args = parser.parse_args()

    print("🔍 Voximplant Pre-flight Check")
    print("=" * 50)

    # 1) Destination phone — fail fast before any HTTP work.
    target = resolve_test_phone(args.to)
    print(f"✅ Destination: {target}")

    # 2) Server reachable + auth.
    check_server(API_BASE_URL)
    auth_kwargs = {}
    if args.email:
        auth_kwargs["email"] = args.email
    if args.password:
        auth_kwargs["password"] = args.password
    auth_headers = get_auth_headers(API_BASE_URL, **auth_kwargs)

    # 3) List phones in the workspace.
    try:
        response = httpx.get(
            f"{API_BASE_URL}/api/phone-numbers",
            headers=auth_headers,
            params={"page": 1, "page_size": 100},
            timeout=10,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"❌ Failed to list workspace phones: {exc}")
        return 1

    items = response.json().get("items", [])
    if not items:
        print("❌ Workspace has no phone numbers configured.")
        print("   Provision a Voximplant DID via the dashboard:")
        print("     /dashboard/settings?tab=phone-numbers → «Добавить номер»")
        return 1

    print(f"\n📞 Workspace phones ({len(items)}):")
    for p in items:
        marker = "•"
        print(
            f"   {marker} {p['phone_number']:18s} "
            f"provider={p['provider']:10s} "
            f"status={p['status']:8s} "
            f"source={p['source']}"
        )

    # 4) Replicate ``get_available_phone_for_workspace``: first active phone
    #    that isn't BYOC_FORWARDING. The API returns rows in DB order, which
    #    is what the picker also sees, so the first match here is the one
    #    that will actually carry the outbound leg.
    candidates = [p for p in items if p["status"] == REQUIRED_STATUS and p["source"] not in EXCLUDED_SOURCES]
    if not candidates:
        print("\n❌ No phone in ACTIVE state (and not BYOC-forwarding) — outbound is blocked.")
        print("   Activate a Voximplant DID before running call tests.")
        return 1

    selected = candidates[0]
    print(
        f"\n🎯 ``/calls/dial`` would use: {selected['phone_number']} "
        f"(provider={selected['provider']}, status={selected['status']})"
    )

    # 5) Provider check.
    if selected["provider"] != REQUIRED_PROVIDER:
        msg_kind = "⚠️  WARNING" if args.allow_twilio else "❌"
        print(f"\n{msg_kind} The selected phone is {selected['provider']!r}, not voximplant.")
        print("   /calls/dial picks the FIRST active non-forwarding phone, so to force")
        print("   Voximplant you need to either:")
        print("     - release/suspend the Twilio DID, or")
        print("     - delete it from the workspace (dashboard → phone numbers → trash icon).")
        if not args.allow_twilio:
            print("\n   Re-run with --allow-twilio to acknowledge and continue anyway.")
            return 3
        # In allow-twilio mode the warning above is enough — fall through.

    # 6) Voice capability check on the selected phone.
    capabilities = selected.get("capabilities") or {}
    if not capabilities.get("voice", False):
        print(f"\n❌ Selected phone has no voice capability: {capabilities!r}")
        print("   Enable voice on the DID before placing call tests.")
        return 1

    print("\n✅ Pre-flight green. Outbound call tests are safe to run.")
    print("   Try: uv run python tests/manual/check_call.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
