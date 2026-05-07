# Manual end-to-end check of the YCLIENTS marketplace integration. See --help.

import argparse
import asyncio
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)


def _section(title: str) -> None:
    print(f"\n{'─' * 60}\n{title}\n{'─' * 60}")


def _resolve(cli_value: str | None, env_var: str, label: str, cli_flag: str) -> str:
    if cli_value:
        return cli_value
    val = os.environ.get(env_var, "").strip()
    if val:
        return val
    print(f"❌ {label} not set. Pass {cli_flag} or export {env_var}.")
    sys.exit(2)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "End-to-end check of the YCLIENTS marketplace integration. "
            "Read-only by default. Requires .env: YCLIENTS_PARTNER_TOKEN, "
            "YCLIENTS_APPLICATION_ID. Usage: tests/manual/check_yclients.py "
            "--salon-id <N> [--book --phone +7...] [--status] [--uninstall]"
        )
    )
    parser.add_argument("--salon-id", help="env: YCLIENTS_TEST_SALON_ID")
    parser.add_argument("--phone", help="env: YCLIENTS_TEST_PHONE; required with --book")
    parser.add_argument("--query", default="", help="Optional substring filter for services.")
    parser.add_argument("--book", action="store_true", help="Exercise the booking write path.")
    parser.add_argument("--status", action="store_true", help="Print integration_status data and exit.")
    parser.add_argument("--uninstall", action="store_true", help="Uninstall the integration from this salon and exit.")
    args = parser.parse_args()

    salon_id_str = _resolve(args.salon_id, "YCLIENTS_TEST_SALON_ID", "salon_id", "--salon-id")
    test_phone = (args.phone or os.environ.get("YCLIENTS_TEST_PHONE", "")).strip()

    from src.config import CONFIG
    from src.enums.integration import IntegrationProviderEnum
    from src.integrations.base import IntegrationContext
    from src.integrations.yclients.client import YclientsClient
    from src.integrations.yclients.provider import (
        execute_tool,
        install_from_marketplace,
        uninstall_from_marketplace,
    )
    from src.integrations.yclients.tools import (
        BOOK_APPOINTMENT,
        FIND_AVAILABLE_SLOTS,
        SEARCH_SERVICES,
    )

    if not (CONFIG.YCLIENTS_PARTNER_TOKEN or "").strip():
        print("❌ YCLIENTS_PARTNER_TOKEN not configured in .env")
        sys.exit(3)
    if CONFIG.YCLIENTS_APPLICATION_ID is None:
        print("❌ YCLIENTS_APPLICATION_ID not configured in .env")
        sys.exit(3)

    salon_id = int(salon_id_str)
    application_id = int(CONFIG.YCLIENTS_APPLICATION_ID)

    # ── --status: read-only diagnostic, exits early ──────────────────
    if args.status:
        _section(f"integration_status salon={salon_id} app={application_id}")
        client = YclientsClient(user_token="", partner_token=CONFIG.YCLIENTS_PARTNER_TOKEN)
        try:
            data = await client.get_integration_status(salon_id, application_id)
        except Exception as e:
            print(f"❌ {type(e).__name__}: {e}")
            sys.exit(3)
        print(data)
        return

    # ── --uninstall: exits early ─────────────────────────────────────
    if args.uninstall:
        _section(f"uninstall salon={salon_id} app={application_id}")
        context = IntegrationContext(
            workspace_id=uuid4(),
            connection_id=uuid4(),
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="manual-test",
            config={"company_id": salon_id, "application_id": application_id},
            credentials={},
        )
        await uninstall_from_marketplace(context)
        print("✅ uninstall request sent (errors logged, not raised)")
        return

    # ── 1. Marketplace install (idempotent) ──────────────────────────
    _section("1. install_from_marketplace")
    try:
        install = await install_from_marketplace({"salon_id": salon_id_str})
    except Exception as e:
        print(f"❌ {type(e).__name__}: {e}")
        sys.exit(3)
    print(f"  external_account_id  : {install.external_account_id}")
    print(f"  external_account_name: {install.external_account_name}")
    print(f"  config               : {install.config}")
    print(f"  credentials keys     : {list(install.credentials.keys())}")
    print("✅ install OK")

    context = IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="manual-test",
        config=install.config,
        credentials=install.credentials,
    )

    # ── 2. search_services ───────────────────────────────────────────
    _section("2. search_services")
    try:
        out = await execute_tool(context, SEARCH_SERVICES.name, {"query": args.query})
    except Exception as e:
        print(f"❌ {type(e).__name__}: {e}")
        sys.exit(4)
    print(out)

    sid_match = re.search(r"id=(\d+)", out)
    if sid_match is None:
        print("\n❌ no services parsed — add at least one service in the YCLIENTS admin.")
        sys.exit(4)
    service_id = int(sid_match.group(1))
    print(f"\n↳ using service_id={service_id} for next steps")

    # ── 3. find_available_slots (tomorrow) ───────────────────────────
    test_date = (datetime.now(tz=UTC).date() + timedelta(days=1)).isoformat()
    _section(f"3. find_available_slots ({test_date})")
    try:
        slots_out = await execute_tool(
            context,
            FIND_AVAILABLE_SLOTS.name,
            {"service_id": service_id, "date": test_date},
        )
    except Exception as e:
        print(f"❌ {type(e).__name__}: {e}")
        sys.exit(5)
    print(slots_out)

    time_match = re.search(r"\b(\d{1,2}:\d{2})\b", slots_out)

    # ── 4. book_appointment (opt-in) ─────────────────────────────────
    if not args.book:
        print("\nℹ️  read-only scenarios passed. Pass --book to exercise the write path.")
        return

    if not test_phone:
        print("\n❌ --book requires --phone or YCLIENTS_TEST_PHONE.")
        sys.exit(6)
    if time_match is None:
        print("\n❌ no slot times parsed — pick a date with availability or seed a slot.")
        sys.exit(6)

    slot_iso = f"{test_date}T{time_match.group(1)}:00"
    _section(f"4. book_appointment ({slot_iso})  ⚠ creates a real booking")
    try:
        booking_out = await execute_tool(
            context,
            BOOK_APPOINTMENT.name,
            {
                "service_id": service_id,
                "datetime": slot_iso,
                "fullname": "Тестовый Клиент",
                "phone": test_phone,
            },
        )
    except Exception as e:
        print(f"❌ {type(e).__name__}: {e}")
        sys.exit(7)
    print(booking_out)
    print("\n⚠ Real booking created. Delete it from the YCLIENTS admin to clean up.")
    print("✅ all scenarios passed.")


if __name__ == "__main__":
    asyncio.run(main())
