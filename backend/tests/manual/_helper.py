import asyncio
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2
import orjson
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.ai.models import MODEL_REGISTRY, Unit
from src.services.knowledge import SUPPORTED_MIMES

API_BASE_URL = "http://localhost:8000"

DEFAULT_EMAIL = "demo@alloya.ru"
DEFAULT_PASSWORD = "DemoPass0+"

DEFAULT_DB_URL = os.environ.get("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/alloya")

TEST_PHONE_ENV_VAR = "ALLOYA_TEST_PHONE"
TEST_FORWARD_PHONE_ENV_VAR = "ALLOYA_TEST_FORWARD_PHONE"


def _resolve_phone(cli_value: str | None, env_var: str, role: str, cli_flag: str) -> str:
    if cli_value:
        return cli_value
    env_value = os.environ.get(env_var, "").strip()
    if env_value:
        return env_value
    print(f"❌ No {role} phone number configured.\n")
    print(f"   Set {env_var} in your shell, e.g.:")
    print(f"     export {env_var}=+70001234567")
    print(f"   or pass {cli_flag} <number> on the CLI.")
    print("\n   Use a number you can answer — these tests place a real call")
    print("   and you validate the audio by picking up.")
    sys.exit(2)


def resolve_test_phone(cli_value: str | None) -> str:
    return _resolve_phone(cli_value, TEST_PHONE_ENV_VAR, "destination", "--to")


def resolve_test_forward_phone(cli_value: str | None) -> str:
    return _resolve_phone(cli_value, TEST_FORWARD_PHONE_ENV_VAR, "forward-target", "--forward")


def check_server(base_url: str) -> None:
    try:
        httpx2.get(f"{base_url}/health", timeout=5)
        print("✅ Server is running")
    except httpx2.ConnectError:
        print("❌ Server is not running!")
        print("💡 Start the server with: make up")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Server check failed: {e}")
        sys.exit(1)


class AuthHeaders(dict):
    _REFRESH_AFTER_SECS = 12 * 60

    def __init__(self, token: str, base_url: str, email: str, password: str) -> None:
        super().__init__({"Authorization": f"Bearer {token}"})
        self._base_url = base_url
        self._email = email
        self._password = password
        self._workspace_id: str | None = None
        self._obtained_at = time.monotonic()

    def select_workspace(self, workspace_id: str) -> None:
        response = httpx2.post(
            f"{self._base_url}/api/auth/switch-workspace",
            headers=dict(self),
            json={"workspace_id": workspace_id},
            timeout=10,
        )
        if response.status_code != 200 or response.json().get("active_workspace_id") != workspace_id:
            raise RuntimeError(
                "Account cannot select the requested workspace; run local make seed or use "
                "explicit credentials for a member of that workspace"
            )
        self["Authorization"] = f"Bearer {response.json()['access_token']}"
        self._workspace_id = workspace_id

    def refresh_if_needed(self) -> None:
        if time.monotonic() - self._obtained_at < self._REFRESH_AFTER_SECS:
            return

        resp = httpx2.post(
            f"{self._base_url}/api/auth/login",
            json={"email": self._email, "password": self._password},
            timeout=10,
        )
        if resp.status_code != 200:
            print(f"⚠️  Token refresh failed ({resp.status_code}), continuing with old token")
            return

        self["Authorization"] = f"Bearer {resp.json()['access_token']}"
        if self._workspace_id is not None:
            self.select_workspace(self._workspace_id)
        self._obtained_at = time.monotonic()
        print("  🔄 Token refreshed")


def ensure_email_verified(email: str, base_url: str, db_url: str = DEFAULT_DB_URL) -> None:
    if not any(host in base_url for host in ("localhost", "127.0.0.1")):
        return

    async def _verify() -> int:
        engine = create_async_engine(db_url, echo=False)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(
                    text(
                        "UPDATE users SET email_verified_at = now() WHERE email = :email AND email_verified_at IS NULL"
                    ),
                    {"email": email},
                )
                return result.rowcount
        finally:
            await engine.dispose()

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            changed = asyncio.run(_verify())
        else:
            with ThreadPoolExecutor(max_workers=1) as executor:
                changed = executor.submit(lambda: asyncio.run(_verify())).result()
        if changed:
            print(f"✅ Marked {email} verified — the spend gate refuses an unverified account")
    except Exception as e:
        print(f"⚠️  Could not verify {email} locally ({e}); dialling harnesses will 403")


def get_auth_headers(base_url: str, email: str = DEFAULT_EMAIL, password: str = DEFAULT_PASSWORD) -> AuthHeaders:
    login_response = httpx2.post(f"{base_url}/api/auth/login", json={"email": email, "password": password}, timeout=10)

    if login_response.status_code == 200:
        token = login_response.json()["access_token"]
        print(f"✅ Logged in as {email}")
        ensure_email_verified(email, base_url)
        return AuthHeaders(token, base_url, email, password)

    register_response = httpx2.post(
        f"{base_url}/api/auth/register",
        json={"email": email, "password": password, "pd_consent": True},
        timeout=10,
    )

    if register_response.status_code not in [200, 201]:
        print(f"❌ Failed to register: {register_response.status_code} - {register_response.text}")
        sys.exit(1)

    token = register_response.json()["access_token"]
    print(f"✅ Registered and logged in as {email}")
    ensure_email_verified(email, base_url)
    return AuthHeaders(token, base_url, email, password)


def get_or_create_assistant_by_name(
    base_url: str,
    auth_headers: dict,
    name: str,
    config: dict,
    update_existing: bool = True,
) -> str:
    response = httpx2.get(f"{base_url}/api/assistants?page_size=100", headers=auth_headers, timeout=10)

    if response.status_code == 200:
        for assistant in response.json().get("items", []):
            if assistant.get("name") == name:
                assistant_id = assistant["id"]
                if update_existing:
                    print(f"📝 Updating existing assistant: {name} ({assistant_id})...")
                    config["name"] = name
                    update_response = httpx2.patch(
                        f"{base_url}/api/assistants/{assistant_id}",
                        headers=auth_headers,
                        json=config,
                        timeout=10,
                    )
                    if update_response.status_code == 200:
                        print(f"✅ Updated assistant: {name} ({assistant_id})")
                    else:
                        print(f"⚠️  Failed to update assistant, using existing: {update_response.status_code}")
                else:
                    print(f"✅ Using existing assistant: {name} ({assistant_id})")
                return assistant_id

    print(f"📝 Creating assistant: {name}...")
    config["name"] = name
    create_response = httpx2.post(f"{base_url}/api/assistants", headers=auth_headers, json=config, timeout=10)

    if create_response.status_code in [200, 201]:
        assistant = create_response.json()
        print(f"✅ Created assistant: {name} ({assistant['id']})")
        return assistant["id"]

    print(f"❌ Failed to create assistant: {create_response.status_code} - {create_response.text}")
    sys.exit(1)


def monitor_call(
    base_url: str,
    auth_headers: dict,
    job_id: str,
    timeout: int = 120,
    on_message: Callable[[dict], None] | None = None,
) -> tuple[bool, dict]:
    start_time = time.time()
    last_message_count = 0

    while time.time() - start_time < timeout:
        try:
            response = httpx2.get(f"{base_url}/api/calls/{job_id}/status", headers=auth_headers, timeout=10)

            if response.status_code != 200:
                print(f"❌ Failed to get status: {response.status_code}")
                return False, {}

            data = response.json()
            status = data.get("status", "unknown")
            messages = data.get("messages", [])

            if on_message:
                for message in messages[last_message_count:]:
                    on_message(message)
            last_message_count = len(messages)

            if status == "completed":
                return True, data
            elif status == "error":
                error = data.get("error", "Unknown error")
                print(f"❌ Call failed: {error}")
                return False, data

            time.sleep(1)

        except Exception as e:
            print(f"❌ Error monitoring call: {e}")
            return False, {}

    print("❌ Timeout waiting for call to complete")
    return False, {}


def cleanup_test_call(base_url: str, auth_headers: dict, call_id: str) -> None:
    print("\n🧹 Cleaning up test call...")
    try:
        response = httpx2.post(f"{base_url}/api/calls/{call_id}/hangup", headers=auth_headers, timeout=10)
        if response.status_code == 200:
            print("✓ Test call cleaned up (phone slot released)")
        else:
            print(f"⚠ Cleanup returned status {response.status_code}: {response.text[:120]}")
    except Exception as e:
        print(f"⚠ Cleanup failed: {e}")


def print_call_summary(data: dict) -> None:
    print("\n📊 Call Summary:")
    print(f"  Duration: {data.get('duration', 0)} seconds")
    print(f"  Messages: {len(data.get('messages', []))}")

    billed_cost = data.get("billed_cost")
    if billed_cost is not None:
        currency = data.get("currency", "EUR")
        print(f"  Billed: {currency} {billed_cost:.4f}")


def fetch_cost_details_from_db(call_id: str, db_url: str = DEFAULT_DB_URL, max_retries: int = 10) -> dict | None:

    async def _query() -> dict | None:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("SELECT cost_details FROM calls WHERE id = :id")
            params = {"id": call_id.replace("-", "")}

            for attempt in range(max_retries):
                async with engine.connect() as conn:
                    result = await conn.execute(stmt, params)
                    row = result.fetchone()

                if not row or not row[0]:
                    if attempt < max_retries - 1:
                        print(f"   Waiting for cost_details in DB... (attempt {attempt + 1}/{max_retries})")
                        await asyncio.sleep(3)
                    continue

                data = row[0]
                if isinstance(data, str):
                    data = orjson.loads(data)

                if data.get("price_total_usd", 0) > 0:
                    print("   cost_details retrieved from DB")
                    return data

                if attempt < max_retries - 1:
                    print(f"   cost_details present but no price yet... (attempt {attempt + 1}/{max_retries})")
                    await asyncio.sleep(3)

            return None
        finally:
            await engine.dispose()

    print(f"\n   Fetching cost_details from DB for {call_id}...")
    try:
        return asyncio.run(_query())
    except Exception as e:
        print(f"   Could not fetch cost_details from DB: {e}")
        return None


def fetch_cost_events_from_db(call_id: str, db_url: str = DEFAULT_DB_URL) -> list[dict]:

    async def _query() -> list[dict]:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("SELECT category, amount, source, detail FROM cost_events WHERE call_id = :id")
            params = {"id": call_id.replace("-", "")}

            async with engine.connect() as conn:
                result = await conn.execute(stmt, params)
                rows = result.fetchall()

            events = []
            for row in rows:
                detail = row[3]
                if isinstance(detail, str):
                    detail = orjson.loads(detail)
                events.append(
                    {
                        "category": row[0],
                        "amount": float(row[1]),
                        "source": row[2],
                        "detail": detail or {},
                    }
                )
            return events
        finally:
            await engine.dispose()

    print(f"\n   Fetching cost_events from DB for {call_id}...")
    try:
        events = asyncio.run(_query())
        print(f"   Found {len(events)} cost event(s)")
        return events
    except Exception as e:
        print(f"   Could not fetch cost_events from DB: {e}")
        return []


def default_message_printer(message: dict) -> None:
    speaker = message.get("speaker", "")
    text = message.get("content", "")

    if speaker == "assistant":
        print(f"  🤖 > {text}")
    elif speaker == "caller":
        print(f"  👤 < {text}")
    elif speaker == "system":
        print(f"  ⚙️  {text}")
    elif speaker == "tool_call":
        print(f"  🔧 {text}")


def get_realtime_pricing_ref(model_id: str) -> dict:

    spec = MODEL_REGISTRY.get(model_id)
    if not spec:
        return {}
    r = spec.rates
    return {
        "input_text": r.get(Unit.INPUT_TEXT_TOKEN, 0.0) * 1_000_000,
        "cached_input_text": r.get(Unit.CACHED_INPUT_TEXT_TOKEN, 0.0) * 1_000_000,
        "output_text": r.get(Unit.OUTPUT_TEXT_TOKEN, 0.0) * 1_000_000,
        "input_audio": r.get(Unit.INPUT_AUDIO_TOKEN, 0.0) * 1_000_000,
        "cached_input_audio": r.get(Unit.CACHED_INPUT_AUDIO_TOKEN, 0.0) * 1_000_000,
        "output_audio": r.get(Unit.OUTPUT_AUDIO_TOKEN, 0.0) * 1_000_000,
    }


def upload_knowledge_document(base_url: str, auth_headers: dict, file_path) -> str:
    file_path = Path(file_path)
    print(f"📄 Uploading {file_path.name}...")

    content_type = SUPPORTED_MIMES.get(file_path.suffix.lower(), "text/markdown")
    with file_path.open("rb") as f:
        response = httpx2.post(
            f"{base_url}/api/knowledge",
            headers=auth_headers,
            files={"file": (file_path.name, f, content_type)},
            timeout=60,
        )

    if response.status_code not in [200, 201]:
        print(f"❌ Upload failed: {response.status_code} - {response.text}")
        sys.exit(1)

    doc = response.json()
    doc_id = doc["id"]
    print(f"   Uploaded: {doc_id} (status: {doc['status']})")
    return doc_id


def wait_for_processing(base_url: str, auth_headers: dict, doc_id: str, timeout: int = 60) -> None:
    print("⏳ Waiting for document processing...")

    start = time.time()
    while time.time() - start < timeout:
        response = httpx2.get(f"{base_url}/api/knowledge/{doc_id}", headers=auth_headers, timeout=10)

        if response.status_code != 200:
            print(f"❌ Failed to check status: {response.status_code}")
            sys.exit(1)

        doc = response.json()
        status = doc["status"]

        if status == "ready":
            print("   Document processed")
            return

        if status == "error":
            print(f"❌ Processing failed: {doc.get('error_message', 'Unknown error')}")
            sys.exit(1)

        time.sleep(2)

    print("❌ Timeout waiting for processing")
    sys.exit(1)


def link_document_to_assistant(base_url: str, auth_headers: dict, assistant_id: str, doc_id: str) -> None:
    print("🔗 Linking document to assistant...")

    response = httpx2.patch(
        f"{base_url}/api/assistants/{assistant_id}",
        headers=auth_headers,
        json={"knowledge_document_ids": [doc_id]},
        timeout=10,
    )

    if response.status_code != 200:
        print(f"❌ Failed to link document: {response.status_code} - {response.text}")
        sys.exit(1)

    linked_docs = response.json().get("knowledge_documents", [])
    print(f"   Assistant now has {len(linked_docs)} knowledge document(s)")


def assign_phone_to_assistant(base_url: str, auth_headers: dict, assistant_id: str) -> tuple[str, str, str | None]:
    response = httpx2.get(f"{base_url}/api/phone-numbers", headers=auth_headers, timeout=10)
    if response.status_code != 200:
        print(f"❌ Failed to list phone numbers: {response.status_code} - {response.text}")
        sys.exit(1)

    active = [p for p in response.json().get("items", []) if p.get("status") == "active" and p["supports_inbound"]]
    if not active:
        print(
            "❌ No active inbound phone numbers in workspace.\n"
            "💡 Provision one first:\n"
            "   • Rent:  POST /api/phone-numbers/rental {country_code, category_name, region_id}\n"
            "   • Forward calls to a receiver assigned to this workspace"
        )
        sys.exit(1)

    phone_item = active[0]
    phone_id = phone_item["id"]
    phone_number = phone_item["phone_number"]
    previous_assistant = phone_item.get("assistant_id")

    if previous_assistant == assistant_id:
        print(f"✅ Phone {phone_number} already assigned to target assistant")
        return phone_id, phone_number, previous_assistant

    print(f"📱 Reassigning {phone_number} to assistant {assistant_id}...")
    update_response = httpx2.patch(
        f"{base_url}/api/phone-numbers/{phone_id}",
        headers=auth_headers,
        json={"assistant_id": assistant_id},
        timeout=10,
    )

    if update_response.status_code != 200:
        print(f"❌ Failed to reassign phone: {update_response.status_code} - {update_response.text}")
        sys.exit(1)

    print(f"✅ Phone {phone_number} assigned to assistant")
    return phone_id, phone_number, previous_assistant


def count_guidelines(assistant_id: str, db_url: str = DEFAULT_DB_URL) -> int:

    async def _query() -> int:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("SELECT COUNT(*) FROM assistant_guidelines WHERE assistant_id = :aid AND status = 'active'")
            async with engine.connect() as conn:
                result = await conn.execute(stmt, {"aid": assistant_id.replace("-", "")})
                return result.scalar() or 0
        finally:
            await engine.dispose()

    return asyncio.run(_query())


def poll_guidelines(assistant_id: str, db_url: str = DEFAULT_DB_URL, max_retries: int = 20) -> list[dict]:

    async def _query() -> list[dict]:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text(
                "SELECT guideline, reason, status, created_at "
                "FROM assistant_guidelines "
                "WHERE assistant_id = :aid AND status = 'active' "
                "ORDER BY created_at DESC"
            )
            params = {"aid": assistant_id.replace("-", "")}

            for attempt in range(max_retries):
                async with engine.connect() as conn:
                    result = await conn.execute(stmt, params)
                    rows = result.fetchall()

                if rows:
                    return [{"guideline": r[0], "reason": r[1], "status": r[2], "created_at": str(r[3])} for r in rows]

                if attempt < max_retries - 1:
                    print(f"   Waiting for guidelines... (attempt {attempt + 1}/{max_retries})")
                    await asyncio.sleep(3)

            return []
        finally:
            await engine.dispose()

    print(f"\n   Polling guidelines for assistant {assistant_id}...")
    try:
        return asyncio.run(_query())
    except Exception as e:
        print(f"   Could not fetch guidelines: {e}")
        return []


def poll_enhanced_prompt(assistant_id: str, db_url: str = DEFAULT_DB_URL, max_retries: int = 20) -> str | None:

    async def _query() -> str | None:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("SELECT enhanced_system_prompt FROM assistants WHERE id = :aid")
            params = {"aid": assistant_id.replace("-", "")}

            for attempt in range(max_retries):
                async with engine.connect() as conn:
                    result = await conn.execute(stmt, params)
                    row = result.fetchone()

                if row and row[0]:
                    return row[0]

                if attempt < max_retries - 1:
                    print(f"   Waiting for enhanced prompt... (attempt {attempt + 1}/{max_retries})")
                    await asyncio.sleep(3)

            return None
        finally:
            await engine.dispose()

    print(f"\n   Polling enhanced_system_prompt for assistant {assistant_id}...")
    try:
        return asyncio.run(_query())
    except Exception as e:
        print(f"   Could not fetch enhanced prompt: {e}")
        return None


def clear_guidelines(assistant_id: str, db_url: str = DEFAULT_DB_URL) -> None:

    async def _delete() -> None:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("DELETE FROM assistant_guidelines WHERE assistant_id = :aid")
            async with engine.connect() as conn:
                await conn.execute(stmt, {"aid": assistant_id.replace("-", "")})
                await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(_delete())


def clear_enhanced_prompt(assistant_id: str, db_url: str = DEFAULT_DB_URL) -> None:

    async def _clear() -> None:
        engine = create_async_engine(db_url, echo=False)
        try:
            stmt = text("UPDATE assistants SET enhanced_system_prompt = NULL WHERE id = :aid")
            async with engine.connect() as conn:
                await conn.execute(stmt, {"aid": assistant_id.replace("-", "")})
                await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(_clear())


def validate_self_improve_results(
    assistant_id: str,
    expect_guidelines: bool,
    baseline_count: int = 0,
    scenario_name: str = "",
) -> tuple[list[str], list[str]]:
    passed, failed = [], []

    if expect_guidelines:
        guidelines = poll_guidelines(assistant_id)
        new_count = len(guidelines) - baseline_count

        if new_count > 0:
            passed.append(f"Guidelines generated ({new_count} new)")
            for g in guidelines[:3]:
                print(f"   • {g['guideline']}")
                print(f"     Reason: {g['reason']}")
        else:
            failed.append(f"No guidelines generated for '{scenario_name}'")

        enhanced = poll_enhanced_prompt(assistant_id)
        if enhanced:
            passed.append(f"Enhanced prompt generated ({len(enhanced)} chars)")
            print(f"   Preview: {enhanced[:200]}...")
        else:
            failed.append(f"No enhanced prompt generated for '{scenario_name}'")

        for g in guidelines[:new_count]:
            text_lower = g["guideline"].lower()
            fact_words = ["€", "$", "price", "preis", "9:00", "17:00", "montag bis", "monday to"]
            if any(w in text_lower for w in fact_words):
                failed.append(f"Guideline contains business fact: '{g['guideline'][:60]}'")
            else:
                passed.append("Guideline is behavioral (no business facts)")

    else:
        time.sleep(15)
        guidelines = poll_guidelines(assistant_id)
        new_count = len(guidelines) - baseline_count

        if new_count == 0:
            passed.append("Correctly skipped reflection (no new guidelines)")
        else:
            failed.append(f"Unexpected: {new_count} guideline(s) generated for control scenario")

    return passed, failed


def find_inbound_call(base_url: str, auth_headers: dict, outbound_call_id: str) -> dict | None:
    response = httpx2.get(
        f"{base_url}/api/calls?page_size=10&sort_by=created_at&sort_order=desc",
        headers=auth_headers,
        timeout=10,
    )

    if response.status_code != 200:
        return None

    for call in response.json().get("items", []):
        if call["id"] == outbound_call_id:
            continue
        if call.get("direction") == "incoming":
            return call

    return None
