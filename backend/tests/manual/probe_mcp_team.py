import argparse
import asyncio
import sys

import httpx2

from src.handlers.call_helpers.tool_dispatch import MCP_TOOL_PREFIX

from ._caller_stream import CallerModel
from ._conversation_spec import API_BASE_URL
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, AuthHeaders, check_server, get_auth_headers
from .probe_realtime_caller import FREE_PREAMBLE, HANG_UP_TOOL, BridgeRun, _bridge_run, format_caller_cost

BITRIX_SERVER = "Bitrix24 Docs MCP"
DEEPWIKI_SERVER = "DeepWiki"
BITRIX_ASSISTANT = "QA Битрикс-эксперт"
DEEPWIKI_ASSISTANT = "QA DeepWiki-эксперт"
TEAM_NAME = "QA Команда MCP"

# One tool per server, so a fired name identifies WHICH server answered.
BITRIX_TOOL = "bitrix-search"
DEEPWIKI_TOOL = "ask_question"


class ProbeFailure(Exception):
    pass


def _expected_tool(connection_id: str, tool: str) -> str:
    return f"{MCP_TOOL_PREFIX}{connection_id.replace('-', '')[:8]}_{tool}"


def _assistants(base_url: str, auth: dict) -> dict[str, str]:
    response = httpx2.get(f"{base_url}/api/assistants?page_size=100", headers=auth, timeout=10)
    response.raise_for_status()
    return {item["name"]: item["id"] for item in response.json().get("items", [])}


def _team(base_url: str, auth: dict, name: str) -> dict:
    response = httpx2.get(f"{base_url}/api/teams?page_size=100", headers=auth, timeout=10)
    response.raise_for_status()
    for item in response.json().get("items", []):
        if item["name"] == name:
            return item
    raise ProbeFailure(f"team «{name}» not found — build it in Команды first")


def _require(names: dict[str, str], wanted: str) -> str:
    if wanted not in names:
        raise ProbeFailure(f"assistant «{wanted}» not found — create it in Ассистенты first")
    return names[wanted]


def _mcp_connections(base_url: str, auth: dict) -> dict[str, dict]:
    response = httpx2.get(f"{base_url}/api/mcp/connections", headers=auth, timeout=10)
    response.raise_for_status()
    return {item["display_name"]: item for item in response.json().get("items", [])}


def _require_server(servers: dict[str, dict], wanted: str) -> dict:
    if wanted not in servers:
        raise ProbeFailure(f"MCP server «{wanted}» not connected — add it in Настройки → MCP-серверы first")
    return servers[wanted]


async def _call(auth: AuthHeaders, assistant_id: str, persona: str) -> BridgeRun:
    auth.refresh_if_needed()
    return await _bridge_run(
        auth,
        assistant_id,
        f"{FREE_PREAMBLE}\n\nТвоя цель в этом звонке: {persona}",
        "medium",
        "free",
        [],
        False,
        None,
        [HANG_UP_TOOL],
        CallerModel.REALTIME,
    )


def _report(label: str, run: BridgeRun) -> None:
    print(f"\n  {label}: tools={run.conv.tools or 'none'}  {format_caller_cost(run.caller_usd, 4)}")
    print("\n".join(f"    {line}" for line in run.conv.dialogue.split("\n")))
    if run.error:
        print(f"    ⚠ bridge error: {run.error}")


def _handoffs(run: BridgeRun) -> int:
    return sum(1 for _, kind in run.rec_a if kind == "handoff")


async def _probe_single(auth: AuthHeaders, assistant_id: str, tool: str, persona: str, label: str) -> bool:
    run = await _call(auth, assistant_id, persona)
    _report(label, run)
    if tool not in run.conv.tools:
        print(f"    ✗ {tool} never fired — the workspace's MCP server did not reach the model")
        return False
    print(f"    ✓ {tool} fired against the live server")
    return True


async def _probe_team(auth: AuthHeaders, entry_id: str, bitrix_tool: str, deepwiki_tool: str) -> bool:
    # One call, two domains: the entry member answers from ITS server, then must route for the other domain.
    persona = (
        "Сначала спроси, какой метод REST API Битрикс24 создаёт сделку. Получив ответ, скажи, что у тебя есть "
        "второй вопрос — уже не про Битрикс, а про открытый репозиторий на GitHub: спроси, как в репозитории "
        "tiangolo/fastapi устроена система зависимостей. Получив оба ответа, попрощайся."
    )
    run = await _call(auth, entry_id, persona)
    _report("team", run)

    ok = True
    if bitrix_tool not in run.conv.tools:
        print(f"    ✗ {bitrix_tool} never fired — the entry member did not use its own server")
        ok = False
    if deepwiki_tool not in run.conv.tools:
        print(f"    ✗ {deepwiki_tool} never fired — routing never reached the DeepWiki member")
        ok = False
    if _handoffs(run) == 0:
        print("    ✗ no handoff — the call never left the entry member")
        ok = False
    if ok:
        print(f"    ✓ both servers used across {_handoffs(run)} handoff(s) — per-member MCP scoping holds")
    return ok


async def _main_async(suites: list[str]) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)

    servers = _mcp_connections(API_BASE_URL, auth)
    if not servers:
        print("❌ no MCP connections in this workspace — add them in Настройки → MCP-серверы first")
        return 2
    print(f"🔌 MCP servers: {', '.join(f'{n} → {c["server_url"]}' for n, c in servers.items())}")

    bitrix_tool = _expected_tool(_require_server(servers, BITRIX_SERVER)["id"], BITRIX_TOOL)
    deepwiki_tool = _expected_tool(_require_server(servers, DEEPWIKI_SERVER)["id"], DEEPWIKI_TOOL)
    names = _assistants(API_BASE_URL, auth)
    results: list[tuple[str, bool]] = []

    if "bitrix" in suites:
        results.append(
            (
                "bitrix",
                await _probe_single(
                    auth,
                    _require(names, BITRIX_ASSISTANT),
                    bitrix_tool,
                    "Спроси, какой метод REST API Битрикс24 создаёт сделку.",
                    "bitrix",
                ),
            )
        )

    if "deepwiki" in suites:
        results.append(
            (
                "deepwiki",
                await _probe_single(
                    auth,
                    _require(names, DEEPWIKI_ASSISTANT),
                    deepwiki_tool,
                    "Спроси, как в репозитории tiangolo/fastapi устроена система зависимостей.",
                    "deepwiki",
                ),
            )
        )

    if "team" in suites:
        team = _team(API_BASE_URL, auth, TEAM_NAME)
        results.append(("team", await _probe_team(auth, team["entry_assistant_id"], bitrix_tool, deepwiki_tool)))

    print(f"\n{'=' * 92}")
    for label, ok in results:
        print(f"  {label:10s} {'PASS' if ok else 'FAIL'}")
    return 0 if all(ok for _, ok in results) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Prove workspace MCP servers reach the model on a live call.")
    parser.add_argument(
        "--suite",
        nargs="+",
        choices=["bitrix", "deepwiki", "team", "all"],
        default=["all"],
        help="Which probes to run.",
    )
    args = parser.parse_args()
    suites = ["bitrix", "deepwiki", "team"] if "all" in args.suite else args.suite
    try:
        sys.exit(asyncio.run(_main_async(suites)))
    except ProbeFailure as e:
        print(f"❌ {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
