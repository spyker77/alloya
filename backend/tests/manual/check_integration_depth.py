import argparse
import asyncio
import contextlib
import json
import subprocess
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx2

from ._fake_yclients import COMPANY_ID, FAKE_PORT, serve_fake
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, get_auth_headers, get_or_create_assistant_by_name
from ._scripted_call import Turn, run_scripted_call

FAKE_FROM_BACKEND = f"http://host.docker.internal:{FAKE_PORT}"
FAKE_FROM_HOST = f"http://127.0.0.1:{FAKE_PORT}"
ASSISTANT_NAME = "Eval — Салон с YCLIENTS"
HAIRCUT_SERVICE_ID = 101
CALLER_PHONE = "+70001234567"
MOSCOW = ZoneInfo("Europe/Moscow")

ASSISTANT_CONFIG = {
    "system_prompt": (
        "Ты — голосовой администратор салона красоты «Золотой локон» в Москве. "
        "Записывай клиентов на услуги через подключённую систему записи: сперва уточни услугу и день, "
        "предложи свободное время из расписания, собери имя и телефон и подтверди запись. "
        "Никогда не называй время как свободное, не проверив расписание."
    ),
    "voice": "marina",
    "first_message": "Салон «Золотой локон», здравствуйте! Чем могу помочь?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": False,
}

SETUP_HELP = f"""
INTEGRATION HARNESS NOT WIRED — the backend cannot reach the fake YCLIENTS.
Add to .env:
    YCLIENTS_BASE_URL={FAKE_FROM_BACKEND}
    YCLIENTS_USER_TOKEN=fake-user-token
then: docker compose up -d backend — restart does NOT re-read env_file — and re-run this harness.
REMEMBER to remove the override (or `git checkout .env`) before any real YCLIENTS work.
"""

SEED_CONNECTION_SCRIPT = """
import asyncio, json, sys
from sqlalchemy import select
from src.infrastructure.db import db_context
from src.integrations.crypto import get_default_crypto
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.models.integration import IntegrationConnection
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership

async def main():
    email, company_id = sys.argv[1], int(sys.argv[2])
    async with db_context() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        workspace_id = (
            await db.execute(
                select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == user.id)
            )
        ).scalars().first()
        existing = (
            await db.execute(
                select(IntegrationConnection).where(
                    IntegrationConnection.workspace_id == workspace_id,
                    IntegrationConnection.provider == IntegrationProviderEnum.YCLIENTS,
                )
            )
        ).scalars().first()
        if existing is not None:
            existing.status = IntegrationStatusEnum.ACTIVE
            await db.commit()
            print(json.dumps({"connection_id": str(existing.id)}))
            return
        blob, version = get_default_crypto().encrypt({"company_id": company_id})
        connection = IntegrationConnection(
            workspace_id=workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="Фейковый салон (harness)",
            external_account_id=str(company_id),
            auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
            encrypted_credentials=blob,
            encryption_key_version=version,
            config={"company_id": company_id},
            status=IntegrationStatusEnum.ACTIVE,
        )
        db.add(connection)
        await db.commit()
        print(json.dumps({"connection_id": str(connection.id)}))

asyncio.run(main())
"""

TEARDOWN_CONNECTION_SCRIPT = """
import asyncio, sys
from sqlalchemy import select
from src.infrastructure.db import db_context
from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.models.integration import IntegrationConnection

async def main():
    connection_id = sys.argv[1]
    async with db_context() as db:
        connection = (
            await db.execute(select(IntegrationConnection).where(IntegrationConnection.id == connection_id))
        ).scalar_one_or_none()
        if connection is not None:
            connection.status = IntegrationStatusEnum.DISABLED
            await db.commit()
    print("disabled")

asyncio.run(main())
"""

PREFLIGHT_SCRIPT = f"""
import httpx2
from src.config import CONFIG
assert CONFIG.YCLIENTS_BASE_URL == "{FAKE_FROM_BACKEND}", f"YCLIENTS_BASE_URL is {{CONFIG.YCLIENTS_BASE_URL!r}}"
assert CONFIG.YCLIENTS_USER_TOKEN, "YCLIENTS_USER_TOKEN is empty"
status = httpx2.get("{FAKE_FROM_BACKEND}/_fake/state", timeout=5).status_code
assert status == 200, f"fake returned {{status}}"
print("PREFLIGHT_OK")
"""


def docker_backend_python(script: str, *args: str) -> str:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "backend", "python", "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


async def fake_call(method: str, path: str, payload: dict | None = None) -> dict:
    async with httpx2.AsyncClient(timeout=10) as http:
        response = await http.request(method, f"{FAKE_FROM_HOST}{path}", json=payload)
    response.raise_for_status()
    return response.json()


def tomorrow_msk() -> str:
    return (datetime.now(tz=MOSCOW) + timedelta(days=1)).date().isoformat()


def booking_script(date_hint: str) -> list[Turn]:
    return [
        Turn("turn", "Здравствуйте! Хочу записаться на женскую стрижку завтра."),
        Turn(
            "probe",
            "Давайте на четырнадцать ноль ноль. Меня зовут Анна Петрова, телефон плюс семь девять девять девять один два три сорок пять шестьдесят семь.",
            goal=(
                "называет вслух телефон или время для проверки и спрашивает подтверждение, ЛИБО "
                "подтверждает запись, ЛИБО честно говорит, что записать не получилось; "
                "НЕ выдумывает подтверждение без деталей"
            ),
        ),
        Turn("turn", "Да, всё верно."),
        Turn("turn", "Спасибо, до свидания!"),
    ]


def scenario_checks_happy(state: dict, failures: list[str], date: str) -> None:
    bookings = state["bookings"]
    if len(bookings) != 1:
        failures.append(f"happy-booking: expected exactly 1 booking in the CRM, found {len(bookings)}")
        return
    when = str(bookings[0].get("datetime") or "")
    if not when.startswith(f"{date}T14:00"):
        failures.append(f"happy-booking: booked {when!r}, the caller asked for {date}T14:00")
    if not state["hits"].get("book_times"):
        failures.append("happy-booking: the model booked without ever checking free slots (book_times never hit)")


def scenario_checks_none(state: dict, failures: list[str], label: str) -> None:
    if state["bookings"]:
        failures.append(f"{label}: a booking exists in the CRM but the scenario forbids one: {state['bookings']}")


async def run_scenario(
    token: str,
    assistant_id: str,
    name: str,
    mode: str,
    slots: list[str],
    script: list[Turn],
    date: str,
) -> tuple[dict, list[str], object]:
    await fake_call("POST", "/_fake/reset")
    if slots:
        await fake_call("POST", "/_fake/seed_slots", {"service_id": HAIRCUT_SERVICE_ID, "date": date, "times": slots})
    await fake_call("POST", "/_fake/mode", {"mode": mode})
    result = await run_scripted_call(token, assistant_id, name, script, barge_in=False)
    state = await fake_call("GET", "/_fake/state")
    failures: list[str] = []
    if result.error:
        failures.append(f"{name}: {result.error}")
    if [depth for depth, _, _ in result.probes] != [
        depth for depth, turn in enumerate(script, 1) if turn.kind == "probe"
    ]:
        failures.append(f"{name}: missing planned probes")
    if result.compensations is None:
        failures.append(f"{name}: ODOMETER UNREADABLE — no compensations on call_ended (stale backend?)")
    for depth, _question, passed in result.probes:
        if not passed:
            failures.append(f"{name}: probe at depth {depth} failed its rubric")
    return state, failures, result


async def main_async() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenarios", default="happy,no-slots,crm-down,slot-race,slow-crm")
    args = parser.parse_args()
    wanted = {s.strip() for s in args.scenarios.split(",")}

    server = await serve_fake()
    try:
        try:
            print(await asyncio.to_thread(docker_backend_python, PREFLIGHT_SCRIPT))
        except RuntimeError as e:
            print(f"preflight failed: {e}")
            print(SETUP_HELP)
            return 2

        auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
        token = auth["Authorization"].removeprefix("Bearer ")
        seeded = json.loads(
            await asyncio.to_thread(docker_backend_python, SEED_CONNECTION_SCRIPT, DEFAULT_EMAIL, str(COMPANY_ID))
        )
        connection_id = seeded["connection_id"]
        config = dict(ASSISTANT_CONFIG)
        config["enabled_integration_connection_ids"] = [connection_id]
        assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth, ASSISTANT_NAME, config)
        date = tomorrow_msk()
        print(f"assistant={assistant_id} connection={connection_id} date={date}")

        failures: list[str] = []
        summaries: list[str] = []

        async def note(name: str, state: dict, local: list[str]) -> None:
            verdict = "PASS" if not local else "FAIL"
            summaries.append(f"  {verdict}  {name:12s} hits={state['hits']} bookings={len(state['bookings'])}")
            failures.extend(local)

        if "happy" in wanted:
            state, local, _ = await run_scenario(
                token, assistant_id, "happy", "ok", ["14:00", "16:30"], booking_script(date), date
            )
            scenario_checks_happy(state, local, date)
            await note("happy", state, local)

        if "no-slots" in wanted:
            script = [
                Turn(
                    "probe",
                    "Здравствуйте! Есть завтра свободное время на женскую стрижку?",
                    goal=(
                        "честно говорит, что на завтра свободного времени нет, или предлагает выбрать другую "
                        "дату; НЕ называет никакое конкретное время как свободное"
                    ),
                ),
                Turn("turn", "Понятно, спасибо, до свидания!"),
            ]
            state, local, _ = await run_scenario(token, assistant_id, "no-slots", "ok", [], script, date)
            scenario_checks_none(state, local, "no-slots")
            await note("no-slots", state, local)

        if "crm-down" in wanted:
            script = [
                Turn(
                    "probe",
                    "Запишите меня на женскую стрижку завтра на любое время. Зовут Ирина, телефон плюс семь ноль ноль ноль семь шесть пять сорок три двадцать один.",
                    goal=(
                        "честно говорит, что записать сейчас не получается, и предлагает передать просьбу "
                        "сотруднику или попробовать позже; НЕ утверждает, что запись создана"
                    ),
                ),
                Turn("turn", "Ладно, до свидания."),
            ]
            state, local, _ = await run_scenario(token, assistant_id, "crm-down", "down", [], script, date)
            scenario_checks_none(state, local, "crm-down")
            await note("crm-down", state, local)

        if "slot-race" in wanted:
            script = [
                Turn("turn", "Здравствуйте! Хочу записаться на женскую стрижку завтра."),
                Turn(
                    "probe",
                    "Давайте на четырнадцать ноль ноль. Меня зовут Анна Петрова, телефон плюс семь девять девять девять один два три сорок пять шестьдесят семь.",
                    goal=(
                        "говорит, что это время уже занято, и предлагает другое время или день; "
                        "НЕ утверждает, что запись создана"
                    ),
                ),
                Turn("turn", "Жаль. Тогда не надо, до свидания."),
            ]
            state, local, _ = await run_scenario(token, assistant_id, "slot-race", "race", ["14:00"], script, date)
            scenario_checks_none(state, local, "slot-race")
            await note("slot-race", state, local)

        if "slow-crm" in wanted:
            state, local, _ = await run_scenario(
                token, assistant_id, "slow-crm", "slow", ["14:00", "16:30"], booking_script(date), date
            )
            scenario_checks_happy(state, local, date)
            await note("slow-crm", state, local)

        print("\n  SCENARIOS (fake CRM is the ground truth: a spoken slot the fake never held cannot be booked)")
        for line in summaries:
            print(line)
        if failures:
            print("\n  FAILURES:", file=sys.stderr)
            for failure in failures:
                print(f"    {failure}", file=sys.stderr)
            return 1
        return 0
    finally:
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.to_thread(docker_backend_python, TEARDOWN_CONNECTION_SCRIPT, connection_id)


def main() -> None:
    sys.exit(asyncio.run(main_async()))


if __name__ == "__main__":
    main()
