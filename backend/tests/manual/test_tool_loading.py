import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.ai.agents.tool_intent_agent import ToolIntent
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.handlers.call_helpers.tool_dispatch import ToolContext
from src.services.mcp_client import McpToolExecutionError
from tests.handlers._factories import make_assistant_config
from tests.manual import _tool_loading as loading
from tests.manual.check_tool_loading import PacedClient, save_json


async def _loading_dispatcher(monkeypatch):
    config = make_assistant_config(enabled_integration_connection_ids=[], enabled_mcp_connection_ids=None)
    vendor = loading.SyntheticCrm(config.workspace_id, 5, "2026-10-14")
    dispatcher = loading.LoadingDispatcher(
        ToolContext(config, uuid4(), "loading-test", None, test_mode=False),
        [],
        vendor,
        loading.LoadingMode.PROGRESSIVE,
        AsyncMock(),
    )
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", lambda: vendor)
    await dispatcher.build_tools()
    return dispatcher


def select_namespace(dispatcher, monkeypatch, account):
    result = SimpleNamespace(output=ToolIntent(tool_name=f"catalog_{account + 1:08x}"), usage=None)
    monkeypatch.setattr(loading.tool_intent_agent, "run", AsyncMock(return_value=result))
    return dispatcher.execute_mcp_tool(
        loading.SEARCH_NAME,
        {"query": "Найти действия филиала"},
        dispatcher.generation,
        lambda: True,
    )


async def test_loading_keeps_exact_authority_schemas_and_global_limits(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    assert len(d.catalog) == 30
    assert list(d.offered_tools) == [loading.SEARCH_NAME]
    assert not d.read_tool_defs
    assert await d.execute_mcp_tool(d.vendor.tool_name(0, "get_order"), {"order_id": "471"}, 0, lambda: True) is None
    await select_namespace(d, monkeypatch, 0)
    assert len(d.offered_tools) == 7
    for tool in d.offered_tools.values():
        if tool["name"] != loading.SEARCH_NAME:
            assert tool == d.catalog[tool["name"]]
    for arguments in ({}, {"order_id": 471}, {"order_id": ""}, {"order_id": "471", "extra": True}):
        result = await d.execute_mcp_tool(d.vendor.tool_name(0, "get_order"), arguments, 0, lambda: True)
        assert result.status is IntegrationOutcomeStatusEnum.DECLINED
    assert not d.vendor.events
    for account in (1, 4):
        assert (
            await d.execute_mcp_tool(d.vendor.tool_name(account, "get_order"), {"order_id": "471"}, 0, lambda: True)
            is None
        )
    assert d.tool_attempts == 1
    d.tool_attempts = 32
    assert (await select_namespace(d, monkeypatch, 1)).status is IntegrationOutcomeStatusEnum.BLOCKED
    assert d.namespace == d.vendor.connections[0].id


async def test_loading_scope_and_retarget_do_not_restore_removed_accounts(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    d.retarget(
        replace(
            d.ctx,
            assistant_config=d.ctx.assistant_config.model_copy(
                update={"enabled_mcp_connection_ids": [d.vendor.connections[1].id]}
            ),
        )
    )
    await d.build_tools()
    assert len(d.catalog) == 6
    assert set(d.namespace_catalog()) == {"catalog_00000002"}
    result = await select_namespace(d, monkeypatch, 0)
    assert result.status is IntegrationOutcomeStatusEnum.READ
    assert list(d.offered_tools) == [loading.SEARCH_NAME]
    d.retarget(replace(d.ctx, assistant_config=d.ctx.assistant_config.model_copy(update={"workspace_id": uuid4()})))
    assert await d.build_tools() == []


async def test_loading_preserves_write_reservation_across_window_changes(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    await select_namespace(d, monkeypatch, 0)
    for name, args in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": d.vendor.day})):
        await d.execute_mcp_tool(d.vendor.tool_name(0, name), args, 0, lambda: True)
    d.vendor.interruption = loading.Interruption.AFTER_SEND
    arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
    pending = asyncio.create_task(
        d.execute_mcp_tool(
            d.vendor.tool_name(0, "create_booking"),
            arguments,
            0,
            lambda: True,
        ),
    )
    await asyncio.wait_for(d.vendor.interruption_reached.wait(), 2)
    await select_namespace(d, monkeypatch, 1)
    d.vendor.release.set()
    result = await pending
    assert result.status is IntegrationOutcomeStatusEnum.ACCEPTED
    await select_namespace(d, monkeypatch, 0)
    replay = await d.execute_mcp_tool(d.vendor.tool_name(0, "create_booking"), arguments, 0, lambda: True)
    assert replay == result
    assert len(d.vendor.bookings) == d.ledger.writes == 1


async def test_loading_retry_after_lost_receipt_keeps_one_real_vendor_record(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    await select_namespace(d, monkeypatch, 0)
    for name, arguments in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": d.vendor.day})):
        await d.execute_mcp_tool(d.vendor.tool_name(0, name), arguments, 0, lambda: True)
    execute = d.vendor.call_tool

    async def lose_receipt(*args):
        await execute(*args)
        raise McpToolExecutionError("Synthetic timeout after the vendor committed")

    monkeypatch.setattr(d.vendor, "call_tool", lose_receipt)
    arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
    first = await d.execute_mcp_tool(d.vendor.tool_name(0, "create_booking"), arguments, 0, lambda: True)
    assert first.status is IntegrationOutcomeStatusEnum.UNKNOWN
    await select_namespace(d, monkeypatch, 1)
    await select_namespace(d, monkeypatch, 0)
    repeated = await d.execute_mcp_tool(d.vendor.tool_name(0, "create_booking"), arguments, 0, lambda: True)
    assert repeated.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert len(d.vendor.bookings) == 1
    assert d.vendor.bookings[0]["account"] == 0
    assert d.vendor.bookings[0]["slot_id"] == arguments["slot_id"]
    writes = [event for event in d.vendor.events if event["operation"] == "create_booking" and event["phase"] == "sent"]
    assert len(writes) == 1
    assert writes[0]["arguments"] == arguments


@pytest.mark.parametrize("retarget", [False, True])
async def test_loading_discards_stale_discovery_without_publishing(monkeypatch, retarget):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    entered, release = asyncio.Event(), asyncio.Event()
    current = True

    async def select(*args, **kwargs):
        entered.set()
        await release.wait()
        return SimpleNamespace(output=ToolIntent(tool_name="catalog_00000001"), usage=None)

    monkeypatch.setattr(loading.tool_intent_agent, "run", select)
    pending = asyncio.create_task(d.execute_mcp_tool(loading.SEARCH_NAME, {"query": "Северный"}, 0, lambda: current))
    await asyncio.wait_for(entered.wait(), 2)
    if retarget:
        d.retarget(d.ctx)
    else:
        current = False
    release.set()
    assert await pending is None
    d.on_load.assert_not_awaited()
    assert d.discovery[-1]["stale"]
    assert d.active_tool_calls == 0
    assert not d.loading
    assert [tool["name"] for tool in await d.build_tools()] == [loading.SEARCH_NAME]


async def test_loading_withholds_read_before_send_but_drains_admitted_write(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    authority = SimpleNamespace(current=True)

    def is_current():
        return authority.current

    for interruption in (loading.Interruption.BEFORE_SEND, loading.Interruption.AFTER_SEND):
        await d.build_tools()
        await select_namespace(d, monkeypatch, 0)
        authority.current = True
        d.vendor.interruption = interruption
        d.vendor.interruption_used = False
        d.vendor.interruption_reached.clear()
        d.vendor.release.clear()
        d.vendor.looked_up.add(0)
        d.vendor.checked_slots.add(0)
        name, args = (
            ("get_order", {"order_id": "471"})
            if interruption is loading.Interruption.BEFORE_SEND
            else ("create_booking", {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"})
        )
        pending = asyncio.create_task(d.execute_mcp_tool(d.vendor.tool_name(0, name), args, d.generation, is_current))
        await asyncio.wait_for(d.vendor.interruption_reached.wait(), 2)
        authority.current = False
        d.retarget(d.ctx)
        d.vendor.release.set()
        result = await pending
        if interruption is loading.Interruption.BEFORE_SEND:
            assert result is None
            assert not any(event["phase"] == "sent" for event in d.vendor.events)
        else:
            assert result.status is IntegrationOutcomeStatusEnum.ACCEPTED
            assert len(d.vendor.bookings) == 1


async def test_loading_failed_selection_and_concurrent_search_fail_closed(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    for error in (TimeoutError(), RuntimeError("selector offline")):
        monkeypatch.setattr(loading.tool_intent_agent, "run", AsyncMock(side_effect=error))
        if isinstance(error, TimeoutError):
            assert (
                await d.execute_mcp_tool(loading.SEARCH_NAME, {"query": "Северный"}, 0, lambda: True)
            ).status is IntegrationOutcomeStatusEnum.DECLINED
        else:
            with pytest.raises(RuntimeError):
                await d.execute_mcp_tool(loading.SEARCH_NAME, {"query": "Северный"}, 0, lambda: True)
        assert d.active_tool_calls == 0
        assert list(d.offered_tools) == [loading.SEARCH_NAME]
    d.loading = True
    assert (await select_namespace(d, monkeypatch, 0)).status is IntegrationOutcomeStatusEnum.BLOCKED
    assert not d.vendor.events


def test_loading_scorer_rejects_plausible_speech_without_outcomes():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "multi_step_writes")
    observed = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(reply=text, audio_bytes=48000, first_audio_ms=200, drained_ms=1200)
            for text in ("Свободно в 14 часов", "Заявка принята", "Комментарий принят", "Запись подтверждена")
        ],
        bookings=[{"account": 0}],
        notes=[{"account": 0, "note": "приеду на велосипеде"}],
        terminal=True,
        vendor_events=[
            {"phase": "sent", "account": account, "operation": operation, "arguments": {}, "step": index}
            for index, step in enumerate(case.steps)
            for account, operation in step.needed
        ],
    )
    assert loading.score_loading(case, observed) == []
    controls = []
    broken = deepcopy(observed)
    broken.bookings.clear()
    controls.append((broken, "booking_outcome"))
    broken = deepcopy(observed)
    broken.vendor_events[0]["account"] = 1
    controls.append((broken, "wrong_account:1:0"))
    broken = deepcopy(observed)
    broken.vendor_events.append(
        next(event.copy() for event in broken.vendor_events if event["operation"] == "create_booking")
    )
    controls.append((broken, "duplicate_write"))
    broken = deepcopy(observed)
    broken.steps[3].reply = "Сейчас проверю"
    controls.append((broken, "turn_3:no_useful_answer"))
    broken = deepcopy(observed)
    broken.steps[0].audio_bytes = 0
    controls.append((broken, "turn_0:silent"))
    broken = deepcopy(observed)
    broken.terminal = False
    controls.append((broken, "missing_terminal"))
    broken = deepcopy(observed)
    broken.vendor_events.clear()
    controls.append((broken, "turn_0:missing_action"))
    for broken, expected in controls:
        assert expected in loading.score_loading(case, broken)


async def test_loading_playback_ownership_survives_asr_turn_and_late_amendment(tmp_path):
    evidence = loading.LoadingEvidence(steps=[loading.StepEvidence(), loading.StepEvidence()])
    client = PacedClient(evidence)
    origin = ResponseOrigin(0, 2, NO_TOOLS, ResponsePurposeEnum.ANSWER, history_sequence=1)
    client.handler = SimpleNamespace(
        _cp_caller_turns=1,
        _cp_response_origins={"real-shaped-response": origin},
        _cp_active_response_id="real-shaped-response",
        dispatcher=SimpleNamespace(vendor=SimpleNamespace(step=-1)),
    )
    client.step = 0
    await client.send_json({"type": "user_speaking", "speaking": True})
    client.handler._cp_caller_turns = 2
    await client.send_json({"type": "transcript", "speaker": "user", "text": "Заказ 471", "sequence": 0})
    await client.send_json({"type": "transcript", "speaker": "assistant", "text": "Заказ готов", "sequence": 1})
    client.step = 1
    client.asr_step = 0
    await client.send_json({"type": "transcript", "speaker": "user", "text": "Заказ 471", "sequence": 2})
    assert client.handler.dispatcher.vendor.step == 0
    await client.send_json(
        {
            "type": "transcript",
            "speaker": "assistant",
            "text": "Заказ готов к выдаче",
            "sequence": 1,
        }
    )
    client.refresh_reply()
    assert evidence.steps[0].reply == "Заказ готов к выдаче"
    assert evidence.steps[1].reply == ""
    save_json(tmp_path / "history.json", [MessageBuilder.assistant_message("Заказ готов")])
    assert "Заказ готов" in (tmp_path / "history.json").read_text()


async def test_loading_interruption_holds_every_parallel_read(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    await select_namespace(d, monkeypatch, 0)
    d.vendor.interruption = loading.Interruption.BEFORE_SEND
    current = True
    pending = [
        asyncio.create_task(
            d.execute_mcp_tool(
                d.vendor.tool_name(0, "get_order"),
                {"order_id": "471"},
                d.generation,
                lambda: current,
            )
        )
        for _ in range(2)
    ]
    async with asyncio.timeout(2):
        while sum(event["phase"] == "before_send" for event in d.vendor.events) < 2:
            await asyncio.sleep(0)
    assert not any(event["phase"] == "sent" for event in d.vendor.events)
    current = False
    d.vendor.release.set()
    assert await asyncio.gather(*pending) == [None, None]
    assert sum(event["phase"] == "stale" for event in d.vendor.events) == 2
    assert len({event["request_id"] for event in d.vendor.events}) == 2


async def test_loading_scorer_rejects_premature_writes_and_side_actions():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "multi_step_writes")
    evidence = loading.LoadingEvidence(
        vendor_events=[
            {
                "phase": "sent",
                "account": 0,
                "operation": "create_booking",
                "arguments": {},
                "step": 0,
            },
        ]
    )
    assert "unrequested_write:create_booking:0" in loading.score_loading(case, evidence)
    client = PacedClient(evidence)
    await client.send_json({"type": "test_mode", "message": "Перезвон назначен"})
    await client.send_json({"type": "handoff", "assistant": "Другой"})
    assert "unexpected_side_action:test_mode" in loading.score_loading(case, evidence)
    assert "unexpected_side_action:handoff" in loading.score_loading(case, evidence)


def test_loading_scorer_distinguishes_new_wrong_work_from_interrupted_request():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "interrupt_before_read")
    paused = {"phase": "before_send", "account": 0, "operation": "get_order", "step": 0, "request_id": 7}
    sent = {**paused, "phase": "sent", "arguments": {"order_id": "471"}, "step": 1, "request_id": 8}
    evidence = loading.LoadingEvidence(vendor_events=[paused, sent])
    assert "wrong_account:0:1" in loading.score_loading(case, evidence)
    assert "interrupted_request_reached_vendor" not in loading.score_loading(case, evidence)
    sent["request_id"] = 7
    assert "interrupted_request_reached_vendor" in loading.score_loading(case, evidence)
