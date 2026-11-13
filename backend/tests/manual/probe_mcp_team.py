import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx2

from src.handlers.call_helpers.tool_dispatch import MCP_TOOL_PREFIX

from ._caller_bridge import (
    FREE_PREAMBLE,
    GEMINI_CALLER_MODEL,
    BridgeRun,
    GeminiCaller,
    bridge_run,
    format_caller_cost,
    save_bridge_run,
)
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, AuthHeaders, check_server, get_auth_headers
from ._judge import judge_goal
from ._speech_chain import frozen_sources, sources_unchanged

BITRIX_GOAL = "Ассистент назвал метод crm.deal.add или crm.item.add с типом «сделка» для создания сделки в Битрикс24"
FASTAPI_GOAL = "Ассистент объяснил, как Depends передаёт результат зависимости обработчику запроса в FastAPI"
BITRIX_SERVER = "Bitrix24 Docs MCP"
DEEPWIKI_SERVER = "DeepWiki"
BITRIX_ASSISTANT = "QA Битрикс-эксперт"
DEEPWIKI_ASSISTANT = "QA DeepWiki-эксперт"
TEAM_NAME = "QA Команда MCP"
BITRIX_TOOL = "bitrix-search"
DEEPWIKI_TOOL = "ask_wiki_question"


class ProbeFailure(Exception):
    pass


def _expected_tool(connection_id: str, tool: str) -> str:
    return f"{MCP_TOOL_PREFIX}{connection_id.replace('-', '')[:8]}_{tool}"


def _require_capability(auth: AuthHeaders, assistant_id: str, tool: str) -> None:
    response = httpx2.get(f"{API_BASE_URL}/api/assistants/{assistant_id}/capabilities", headers=auth, timeout=30)
    response.raise_for_status()
    if tool not in {item["name"] for item in response.json()["tools"]}:
        raise ProbeFailure(f"{tool} is absent from the saved assistant's discovered catalog")


def _execution_checks(run: BridgeRun, tools: dict[str, str]) -> dict[str, bool]:
    outcomes = [event["action_outcome"] for event in run.events if event.get("action_outcome")]
    successful = {"read", "accepted", "confirmed"}
    return {
        "transport": run.error is None and run.termination is not None,
        "tool_execution": all(
            any(
                item["tool_name"] == name and item["assistant_id"] == owner and item["outcome"] in successful
                for item in outcomes
            )
            for name, owner in tools.items()
        ),
        "no_failed_actions": bool(outcomes) and all(item["outcome"] in successful for item in outcomes),
        "scoped_actions": all(tools.get(item["tool_name"]) == item["assistant_id"] for item in outcomes),
    }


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
    instructions = f"{FREE_PREAMBLE}\n\nТвоя цель в этом звонке: {persona}"
    return await bridge_run(
        auth,
        assistant_id,
        instructions,
        GeminiCaller(GEMINI_CALLER_MODEL, True),
        [],
        False,
        None,
    )


def _report(label: str, run: BridgeRun) -> None:
    print(f"\n  {label}: tools={run.conv.tools or 'none'}  {format_caller_cost(run.caller_usd, 4)}")
    print("\n".join(f"    {line}" for line in run.conv.dialogue.split("\n")))
    if run.error:
        print(f"    ⚠ bridge error: {run.error}")


def _handoffs(run: BridgeRun) -> int:
    return sum(1 for _, kind in run.rec_a if kind == "handoff")


async def _probe_single(
    auth: AuthHeaders,
    assistant_id: str,
    tool: str,
    persona: str,
    goal: str,
    label: str,
    output: Path,
    sources: dict,
) -> dict[str, bool]:
    run = await _call(auth, assistant_id, persona)
    _report(label, run)
    checks = _execution_checks(run, {tool: assistant_id})
    save_bridge_run(
        run, output / label, {"persona": persona, "goal": goal, "tools": {tool: assistant_id}, "sources": sources}
    )
    checks["customer_outcome"] = (await judge_goal(goal, run.conv.dialogue)).passed if all(checks.values()) else False
    checks["source_stable"] = sources_unchanged(sources)
    print(f"    checks: {checks}")
    return checks


async def _probe_team(
    auth: AuthHeaders,
    entry_id: str,
    tools: dict[str, str],
    output: Path,
    sources: dict,
) -> dict[str, bool]:
    persona = (
        "Сначала спроси, какой метод REST API Битрикс24 создаёт сделку. Получив ответ, скажи, что у тебя есть "
        "второй вопрос — уже не про Битрикс, а про открытый репозиторий на GitHub: спроси, как в репозитории "
        "tiangolo/fastapi устроена система зависимостей. Получив оба ответа, попрощайся."
    )
    goal = f"{BITRIX_GOAL}. {FASTAPI_GOAL}."
    run = await _call(auth, entry_id, persona)
    _report("team", run)
    checks = _execution_checks(run, tools)
    checks["handoff"] = _handoffs(run) > 0
    save_bridge_run(run, output / "team", {"persona": persona, "goal": goal, "tools": tools, "sources": sources})
    checks["customer_outcome"] = (await judge_goal(goal, run.conv.dialogue)).passed if all(checks.values()) else False
    checks["source_stable"] = sources_unchanged(sources)
    print(f"    checks: {checks}")
    return checks


async def _main_async(suites: list[str], output: Path) -> int:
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
    tools = {
        bitrix_tool: _require(names, BITRIX_ASSISTANT),
        deepwiki_tool: _require(names, DEEPWIKI_ASSISTANT),
    }
    for tool, assistant_id in tools.items():
        _require_capability(auth, assistant_id, tool)
    sources = frozen_sources()
    output.mkdir(parents=True, exist_ok=False)
    results: list[tuple[str, dict[str, bool]]] = []

    if "bitrix" in suites:
        results.append(
            (
                "bitrix",
                await _probe_single(
                    auth,
                    _require(names, BITRIX_ASSISTANT),
                    bitrix_tool,
                    "Спроси, какой метод REST API Битрикс24 создаёт сделку.",
                    BITRIX_GOAL,
                    "bitrix",
                    output,
                    sources,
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
                    FASTAPI_GOAL,
                    "deepwiki",
                    output,
                    sources,
                ),
            )
        )

    if "team" in suites:
        team = _team(API_BASE_URL, auth, TEAM_NAME)
        results.append(("team", await _probe_team(auth, team["entry_assistant_id"], tools, output, sources)))

    print(f"\n{'=' * 92}")
    for label, checks in results:
        print(f"  {label:10s} {'PASS' if all(checks.values()) else 'FAIL'}")
    (output / "checks.json").write_text(json.dumps(dict(results), ensure_ascii=False, indent=2))
    return 0 if all(all(checks.values()) for _, checks in results) else 1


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
        output = Path(__file__).resolve().parents[2] / "output" / f"mcp-team-{datetime.now(UTC):%Y%m%d-%H%M%S}"
        sys.exit(asyncio.run(_main_async(suites, output)))
    except ProbeFailure as e:
        print(f"❌ {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
