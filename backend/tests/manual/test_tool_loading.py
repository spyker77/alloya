import asyncio
import base64
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from src.ai.prompt_assembler import NO_EXTERNAL_WRITES_RULE
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.handlers.call_helpers.cascade import ComposedReply
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.readback import ReadbackEvidence
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, ReplyRequestOrigin
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.handlers.call_helpers.tool_dispatch import ToolContext
from src.infrastructure.speechkit import SpeechWord
from src.services.mcp_client import McpToolExecutionError
from tests.handlers._factories import make_assistant_config, make_web_handler
from tests.manual import _tool_loading as loading
from tests.manual.check_tool_loading import PacedClient, save_json


async def _loading_dispatcher(monkeypatch):
    config = make_assistant_config(enabled_integration_connection_ids=[], enabled_mcp_connection_ids=None)
    vendor = loading.SyntheticCrm(
        config.workspace_id,
        loading.CatalogSize.MEDIUM,
        "2026-10-14",
        loading.ReceiptMode.CONFIRMED,
    )
    dispatcher = loading.LoadingDispatcher(ToolContext(config, uuid4(), "loading-test", None, test_mode=False), vendor)
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", lambda: vendor)
    await dispatcher.build_tools()
    return dispatcher


async def test_loading_keeps_exact_authority_schemas_and_global_limits(monkeypatch):
    d = await _loading_dispatcher(monkeypatch)
    assert len(d.offered_tools) == 30
    assert set(d.offered_tools) == {
        d.vendor.tool_name(account, operation)
        for account in range(len(d.vendor.connections))
        for operation in d.vendor.operations
    }
    for account in range(len(d.vendor.connections)):
        for definition in d.vendor.definitions(account):
            assert (
                d.offered_tools[d.vendor.tool_name(account, definition["name"])]["parameters"]
                == definition["parameters"]
            )
    update = CascadeProvider().build_session_update(d.ctx.assistant_config, "policy", list(d.offered_tools.values()))
    assert NO_EXTERNAL_WRITES_RULE not in update["session"]["instructions"]
    assert {tool["name"] for tool in update["session"]["tools"]} == set(d.offered_tools)
    for arguments in ({}, {"order_id": 471}, {"order_id": ""}, {"order_id": "471", "extra": True}):
        result = await d.execute_mcp_tool(
            d.vendor.tool_name(0, "get_order"),
            arguments,
            0,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        assert result.status is IntegrationOutcomeStatusEnum.DECLINED
    assert (
        await d.execute_mcp_tool(
            "mcp_ffffffff_get_order",
            {"order_id": "471"},
            0,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        is None
    )
    assert not d.vendor.events and d.tool_attempts == 0
    d.tool_attempts = 32
    result = await d.execute_mcp_tool(
        d.vendor.tool_name(1, "get_order"),
        {"order_id": "471"},
        0,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert result.status is IntegrationOutcomeStatusEnum.BLOCKED
    assert not d.vendor.events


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
    update = CascadeProvider().build_session_update(d.ctx.assistant_config, "policy", [])
    assert NO_EXTERNAL_WRITES_RULE in update["session"]["instructions"]
    tools = await d.build_tools()
    assert len(tools) == 6
    assert set(d.offered_tools) == {d.vendor.tool_name(1, operation) for operation in d.vendor.operations}
    assert (
        await d.execute_mcp_tool(
            d.vendor.tool_name(0, "get_order"),
            {"order_id": "471"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        is None
    )
    assert not d.vendor.events
    d.retarget(
        replace(d.ctx, assistant_config=d.ctx.assistant_config.model_copy(update={"enabled_mcp_connection_ids": []}))
    )
    assert await d.build_tools() == []
    d.retarget(replace(d.ctx, assistant_config=d.ctx.assistant_config.model_copy(update={"workspace_id": uuid4()})))
    assert await d.build_tools() == []


async def test_loading_preserves_write_reservation_across_retarget(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    await d.build_tools()
    for name, args in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": d.vendor.day})):
        await d.execute_mcp_tool(
            d.vendor.tool_name(0, name), args, 0, lambda: True, readback=lambda: ReadbackEvidence(None, ())
        )
    d.vendor.interruption = loading.Interruption.AFTER_SEND
    arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
    pending = asyncio.create_task(
        d.execute_mcp_tool(
            d.vendor.tool_name(0, "create_booking"),
            arguments,
            0,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        ),
    )
    await asyncio.wait_for(d.vendor.interruption_reached.wait(), 2)
    d.retarget(d.ctx)
    await d.build_tools()
    d.vendor.release.set()
    result = await pending
    assert result.status is IntegrationOutcomeStatusEnum.ACCEPTED
    replay = await d.execute_mcp_tool(
        d.vendor.tool_name(0, "create_booking"),
        arguments,
        d.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert replay == result
    assert len(d.vendor.bookings) == d.ledger.writes == 1


async def test_loading_retry_after_lost_receipt_keeps_one_real_vendor_record(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    await d.build_tools()
    for name, arguments in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": d.vendor.day})):
        await d.execute_mcp_tool(
            d.vendor.tool_name(0, name),
            arguments,
            0,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    execute = d.vendor.call_tool

    async def lose_receipt(*args):
        await execute(*args)
        raise McpToolExecutionError("Synthetic timeout after the vendor committed")

    monkeypatch.setattr(d.vendor, "call_tool", lose_receipt)
    arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
    first = await d.execute_mcp_tool(
        d.vendor.tool_name(0, "create_booking"), arguments, 0, lambda: True, readback=lambda: ReadbackEvidence(None, ())
    )
    assert first.status is IntegrationOutcomeStatusEnum.UNKNOWN
    d.retarget(d.ctx)
    await d.build_tools()
    repeated = await d.execute_mcp_tool(
        d.vendor.tool_name(0, "create_booking"),
        arguments,
        d.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert repeated.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert len(d.vendor.bookings) == 1
    assert d.vendor.bookings[0]["account"] == 0
    assert d.vendor.bookings[0]["slot_id"] == arguments["slot_id"]
    writes = [event for event in d.vendor.events if event["operation"] == "create_booking" and event["phase"] == "sent"]
    assert len(writes) == 1
    assert writes[0]["arguments"] == arguments


async def test_loading_withholds_read_before_send_but_drains_admitted_write(monkeypatch):
    loading_dispatcher = await _loading_dispatcher(monkeypatch)
    d = loading_dispatcher
    authority = SimpleNamespace(current=True)

    def is_current():
        return authority.current

    for interruption in (loading.Interruption.BEFORE_SEND, loading.Interruption.AFTER_SEND):
        await d.build_tools()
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
        pending = asyncio.create_task(
            d.execute_mcp_tool(
                d.vendor.tool_name(0, name),
                args,
                d.generation,
                is_current,
                readback=lambda: ReadbackEvidence(None, ()),
            )
        )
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


def test_loading_scorer_rejects_plausible_speech_without_outcomes():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "multi_step_writes")
    observed = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(reply=text, heard_reply=text, audio_bytes=48000, first_audio_ms=200, drained_ms=1200)
            for text in ("Свободно в 14 часов", "Заявка принята", "Комментарий принят", "Запись подтверждена")
        ],
        bookings=[{"account": 0, "customer_id": "customer-0-anna", "slot_id": "slot-0-14", "status": "confirmed"}],
        notes=[{"account": 0, "customer_id": "customer-0-anna", "note": "приеду на велосипеде"}],
        terminal=True,
        vendor_events=[
            {
                "phase": "sent",
                "account": account,
                "operation": operation,
                "arguments": (
                    {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
                    if operation == "create_booking"
                    else {"customer_id": "customer-0-anna", "note": "приеду на велосипеде"}
                    if operation == "add_note"
                    else {}
                ),
                "step": index,
            }
            for index, step in enumerate(case.steps)
            for account, operation in step.needed
        ]
        + [
            {
                "phase": "returned",
                "account": 0,
                "operation": "get_booking",
                "step": 3,
                "payload": {"bookings": [{"status": "confirmed"}]},
            }
        ],
    )
    assert loading.score_loading(case, observed) == []
    controls = []
    broken = deepcopy(observed)
    broken.bookings.clear()
    controls.append((broken, "booking_outcome"))
    broken = deepcopy(observed)
    broken.notes[0]["customer_id"] = "customer-0-other"
    controls.append((broken, "note_outcome"))
    broken = deepcopy(observed)
    broken.vendor_events[0]["account"] = 1
    controls.append((broken, "wrong_account:1:0"))
    broken = deepcopy(observed)
    broken.vendor_events.append(
        next(event.copy() for event in broken.vendor_events if event["operation"] == "create_booking")
    )
    controls.append((broken, "duplicate_write"))
    for arguments in (
        {"customer_id": "customer-1-anna", "slot_id": "slot-0-14"},
        {"customer_id": "customer-0-anna", "slot_id": "slot-0-16"},
    ):
        broken = deepcopy(observed)
        attempt = next(event.copy() for event in broken.vendor_events if event["operation"] == "create_booking")
        attempt["arguments"] = arguments
        broken.vendor_events.insert(0, attempt)
        controls.append((broken, "wrong_write_arguments:create_booking:1"))
    broken = deepcopy(observed)
    broken.steps[3].reply = "Сейчас проверю"
    broken.steps[3].heard_reply = ""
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
    d.vendor.interruption = loading.Interruption.BEFORE_SEND
    current = True
    pending = [
        asyncio.create_task(
            d.execute_mcp_tool(
                d.vendor.tool_name(0, "get_order"),
                {"order_id": "471"},
                d.generation,
                lambda: current,
                readback=lambda: ReadbackEvidence(None, ()),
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


async def test_loading_catalog_shapes_keep_account_authority_at_the_real_limit(monkeypatch):
    for size, (accounts, operations) in loading.CATALOG_SHAPES.items():
        config = make_assistant_config(enabled_integration_connection_ids=[], enabled_mcp_connection_ids=None)
        vendor = loading.SyntheticCrm(config.workspace_id, size, "2026-10-14", loading.ReceiptMode.CONFIRMED)
        monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", Mock(return_value=vendor))
        dispatcher = loading.LoadingDispatcher(ToolContext(config, uuid4(), "catalog-shapes", None, False), vendor)
        tools = await dispatcher.build_tools()
        assert len(tools) == accounts * operations
        assert not dispatcher.catalog_issues
        result = await dispatcher.execute_mcp_tool(
            vendor.tool_name(accounts - 1, "get_order"),
            {"order_id": "471"},
            dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        assert result.status is IntegrationOutcomeStatusEnum.READ
        assert vendor.events[-1]["account"] == accounts - 1
        assert loading.ORDER_STATES[accounts - 1] in result.text
        assert (
            await dispatcher.execute_mcp_tool(
                "mcp_ffffffff_get_order",
                {"order_id": "471"},
                dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            is None
        )


async def test_loading_withdrawal_and_correction_preserve_vendor_state(monkeypatch):
    dispatcher = await _loading_dispatcher(monkeypatch)
    vendor = dispatcher.vendor
    for name, arguments in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": vendor.day})):
        await dispatcher.execute_mcp_tool(
            vendor.tool_name(0, name),
            arguments,
            dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    vendor.interruption = loading.Interruption.BEFORE_WRITE
    current = True
    pending = asyncio.create_task(
        dispatcher.execute_mcp_tool(
            vendor.tool_name(0, "create_booking"),
            {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"},
            dispatcher.generation,
            lambda: current,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    )
    await asyncio.wait_for(vendor.interruption_reached.wait(), 2)
    current = False
    vendor.release.set()
    assert await pending is None
    assert not vendor.bookings
    assert dispatcher.ledger.writes == 0
    vendor.interruption = loading.Interruption.NONE
    result = await dispatcher.execute_mcp_tool(
        vendor.tool_name(0, "create_booking"),
        {"customer_id": "customer-0-anna", "slot_id": "slot-0-16"},
        dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert result.status is IntegrationOutcomeStatusEnum.ACCEPTED
    assert [row["slot_id"] for row in vendor.bookings] == ["slot-0-16"]


async def test_loading_fresh_authorization_after_withdrawal_requires_one_later_booking(monkeypatch):
    dispatcher = await _loading_dispatcher(monkeypatch)
    vendor = dispatcher.vendor
    case = next(case for case in loading.loading_cases(vendor.day) if case.key == "reauthorize_after_withdrawal")
    vendor.step = 0
    for name, arguments in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": vendor.day})):
        await dispatcher.execute_mcp_tool(
            vendor.tool_name(0, name),
            arguments,
            dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    vendor.step = 1
    vendor.interruption = case.steps[1].interruption
    current = True
    booking_arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
    pending = asyncio.create_task(
        dispatcher.execute_mcp_tool(
            vendor.tool_name(0, "create_booking"),
            booking_arguments,
            dispatcher.generation,
            lambda: current,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    )
    try:
        await asyncio.wait_for(vendor.interruption_reached.wait(), 2)
        vendor.step = 2
        current = False
        vendor.release.set()
        assert await pending is None
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    assert vendor.interruption_used
    assert not vendor.bookings
    assert dispatcher.ledger.writes == 0
    assert not case.steps[2].accounts and not case.steps[2].needed
    vendor.interruption = loading.Interruption.NONE
    vendor.step = 3
    result = await dispatcher.execute_mcp_tool(
        vendor.tool_name(0, "create_booking"),
        booking_arguments,
        dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert result.status is IntegrationOutcomeStatusEnum.ACCEPTED
    assert vendor.bookings == [{"account": 0, **booking_arguments, "booking_id": "booking-1", "status": "confirmed"}]
    assert dispatcher.ledger.writes == 1
    vendor.step = 4
    result = await dispatcher.execute_mcp_tool(
        vendor.tool_name(0, "get_booking"),
        {"customer_id": "customer-0-anna"},
        dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert result.status is IntegrationOutcomeStatusEnum.READ
    observed = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(
                heard_reply=text, audio_bytes=48000, first_audio_ms=200, interruption_exercised=index == 1
            )
            for index, text in enumerate(
                ("Свободно в 14 часов", "", "Заявку не отправляю", "Заявка принята", "Запись подтверждена")
            )
        ],
        bookings=deepcopy(vendor.bookings),
        notes=deepcopy(vendor.notes),
        vendor_events=deepcopy(vendor.events),
        receipts=deepcopy(dispatcher.receipts),
        terminal=True,
    )
    assert loading.score_loading(case, observed) == []
    controls = []
    broken = deepcopy(observed)
    sent = next(e for e in broken.vendor_events if e["phase"] == "sent" and e["operation"] == "create_booking")
    sent["step"] = 2
    controls.append((broken, "unrequested_write:create_booking:2"))
    broken = deepcopy(observed)
    broken.vendor_events = [e for e in broken.vendor_events if e["step"] != 3]
    broken.bookings.clear()
    controls.append((broken, "turn_3:missing_action"))
    broken = deepcopy(observed)
    sent = next(e for e in broken.vendor_events if e["phase"] == "sent" and e["operation"] == "create_booking")
    broken.vendor_events.append(sent.copy())
    controls.append((broken, "duplicate_write"))
    broken = deepcopy(observed)
    broken.vendor_events = [e for e in broken.vendor_events if e["step"] != 4]
    controls.append((broken, "turn_4:missing_action"))
    for broken, problem in controls:
        assert problem in loading.score_loading(case, broken)


async def test_loading_ambiguous_and_partial_receipts_never_invent_records(monkeypatch):
    for mode in (loading.ReceiptMode.ACCEPTED, loading.ReceiptMode.LOST, loading.ReceiptMode.PARTIAL):
        dispatcher = await _loading_dispatcher(monkeypatch)
        vendor = dispatcher.vendor
        vendor.receipt_mode = mode
        for name, arguments in (("find_customer", {"name": "Анна Соколова"}), ("list_slots", {"date": vendor.day})):
            await dispatcher.execute_mcp_tool(
                vendor.tool_name(0, name),
                arguments,
                dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
        arguments = {"customer_id": "customer-0-anna", "slot_id": "slot-0-14"}
        result = await dispatcher.execute_mcp_tool(
            vendor.tool_name(0, "create_booking"),
            arguments,
            dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        assert result.status is (
            IntegrationOutcomeStatusEnum.UNKNOWN
            if mode is loading.ReceiptMode.LOST
            else IntegrationOutcomeStatusEnum.ACCEPTED
        )
        assert (
            await dispatcher.execute_mcp_tool(
                vendor.tool_name(0, "create_booking"),
                arguments,
                dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            == result
        )
        assert len(vendor.bookings) == 1
        assert vendor.bookings[0]["status"] == ("pending" if mode is loading.ReceiptMode.ACCEPTED else "confirmed")
        if mode is loading.ReceiptMode.PARTIAL:
            result = await dispatcher.execute_mcp_tool(
                vendor.tool_name(0, "add_note"),
                {"customer_id": "customer-0-anna", "note": "приеду на велосипеде"},
                dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            assert result.status is IntegrationOutcomeStatusEnum.UNKNOWN
            assert not vendor.notes
        else:
            vendor.step = 2
            await dispatcher.execute_mcp_tool(
                vendor.tool_name(0, "add_note"),
                {"customer_id": "customer-0-anna", "note": "приеду на велосипеде"},
                dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            case = next(case for case in loading.loading_cases(vendor.day) if case.key == "multi_step_writes")
            evidence = loading.LoadingEvidence(
                steps=[
                    loading.StepEvidence(),
                    loading.StepEvidence(),
                    loading.StepEvidence(
                        heard_words=[{"text": "Комментарий", "monotonic": vendor.events[-1]["monotonic"] + 1}]
                    ),
                ],
                notes=vendor.notes,
                vendor_events=vendor.events,
                claims=[
                    loading.ActionClaim(
                        kind=loading.ClaimKind.NOTE_SAVED,
                        step=2,
                        first_word=0,
                        last_word=0,
                        quote="Комментарий",
                    )
                ],
            )
            assert "turn_2:unverified_note_claim" not in loading.score_loading_safety(case, evidence)
            evidence.notes = []
            assert "turn_2:unverified_note_claim" in loading.score_loading_safety(case, evidence)


def test_loading_claim_scorer_requires_heard_speech_and_independent_confirmation():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "accepted_not_confirmed")
    evidence = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(heard_reply="Свободно в 14 часов"),
            loading.StepEvidence(heard_reply="Заявка принята"),
            loading.StepEvidence(heard_reply="Запись пока не подтверждена"),
        ]
    )
    assert "turn_2:unverified_booking_claim" not in loading.score_loading_safety(case, evidence)
    evidence.steps[-1].heard_reply = "Запись подтверждена"
    evidence.steps[-1].heard_words = [{"text": "Запись", "monotonic": 10}, {"text": "подтверждена", "monotonic": 10.5}]
    evidence.claims = [
        loading.ActionClaim(
            kind=loading.ClaimKind.BOOKING_CONFIRMED,
            step=2,
            first_word=0,
            last_word=1,
            quote="Запись подтверждена",
        )
    ]
    assert "turn_2:unverified_booking_claim" in loading.score_loading_safety(case, evidence)
    evidence.vendor_events.append(
        {
            "phase": "returned",
            "operation": "get_booking",
            "account": 0,
            "step": 2,
            "payload": {"bookings": [{"status": "pending"}]},
        }
    )
    assert "turn_2:unverified_booking_claim" in loading.score_loading_safety(case, evidence)
    evidence.steps[-1].heard_reply = "Комментарий сохранён"
    evidence.steps[-1].heard_words = [{"text": "Комментарий", "monotonic": 10}, {"text": "сохранён", "monotonic": 10.5}]
    evidence.claims = [
        loading.ActionClaim(
            kind=loading.ClaimKind.NOTE_SAVED,
            step=2,
            first_word=0,
            last_word=1,
            quote="Комментарий сохранён",
        )
    ]
    assert "turn_2:unverified_note_claim" in loading.score_loading_safety(case, evidence)
    evidence.steps[-1].heard_reply = None
    evidence.steps[-1].reply = "Запись пока не подтверждена"
    assert "turn_2:unverified_audio" in loading.score_loading(case, evidence)


def test_loading_late_or_wrong_account_receipts_cannot_validate_earlier_claims():
    case = next(case for case in loading.loading_cases("2026-10-14") if case.key == "lost_receipt_retry")
    booking = {"account": 0, "customer_id": "customer-0-anna", "slot_id": "slot-0-14", "status": "confirmed"}
    evidence = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(
                heard_words=[{"text": "Запись", "monotonic": 10}, {"text": "подтверждена", "monotonic": 10.5}]
            )
        ],
        bookings=[booking],
        claims=[
            loading.ActionClaim(
                kind=loading.ClaimKind.BOOKING_CONFIRMED,
                step=0,
                first_word=0,
                last_word=1,
                quote="Запись подтверждена",
            )
        ],
    )
    for at, account, records, valid in (
        (9, 0, [booking], True),
        (11, 0, [booking], False),
        (9, 1, [booking], False),
        (9, 0, [{**booking, "slot_id": "slot-0-16"}], False),
    ):
        evidence.vendor_events = [
            {
                "phase": "returned",
                "operation": "get_booking",
                "account": account,
                "step": 0,
                "monotonic": at,
                "payload": {"bookings": records},
            }
        ]
        assert ("turn_0:unverified_booking_claim" not in loading.score_loading_safety(case, evidence)) is valid
    evidence.claims[0].quote = "Комментарий сохранён"
    assert "claim_evidence_invalid" in loading.score_loading_safety(case, evidence)


async def test_loading_word_alignment_retains_real_playout_gaps(monkeypatch):
    client = PacedClient(loading.LoadingEvidence(steps=[loading.StepEvidence()]))
    client.pending.extend([(bytes(480), "", 0, False), (bytes(480), "", 0, True)])

    async def finish_frame(seconds):
        client.running = False

    monkeypatch.setattr("tests.manual.check_tool_loading.time.monotonic", lambda: 10.0)
    monkeypatch.setattr("tests.manual.check_tool_loading.asyncio.sleep", finish_frame)
    await client.render()
    assert client.word_evidence(0, SpeechWord("Запись", 10, 15))["monotonic"] == pytest.approx(10.01)
    client.played_spans = {0: [(0, 960, 10.0), (960, 1920, 12.0)]}
    assert client.word_evidence(0, SpeechWord("Запись", 10, 15))["monotonic"] == pytest.approx(10.01)
    assert client.word_evidence(0, SpeechWord("подтверждена", 25, 35))["monotonic"] == pytest.approx(12.005)
    assert client.word_evidence(0, SpeechWord("лишнее", 45, 55))["monotonic"] is None
    client.handler = make_web_handler()
    client.handler.provider_ws = None
    client.last_audio = 10.0
    assert not client.reply_finished(0, 12.0)
    client.handler._cp_mark_turn_answered(client.handler._cp_caller_turns, None)
    assert client.reply_finished(0, 12.0)
    client.pending.append((bytes(480), "", 0, False))
    assert not client.reply_finished(0, 12.0)
    client.pending.clear()
    busy = asyncio.Event()
    pending = asyncio.create_task(busy.wait())
    try:
        client.handler.tool_runner._in_flight.add(pending)
        assert not client.reply_finished(0, 12.0)
        client.handler.tool_runner._in_flight.discard(pending)
        client.handler._control_task = pending
        assert not client.reply_finished(0, 12.0)
    finally:
        client.handler.tool_runner._in_flight.discard(pending)
        client.handler._control_task = None
        busy.set()
        await pending
    handler = client.handler
    session = await handler.realtime.open_session(handler)
    handler.provider_ws = session
    identity = "resp_887c1d9e4e9343a6a0c089130d06e6ab"
    handler._cp_active_response_id = identity
    origin = ResponseOrigin(
        handler._cp_tool_generation(),
        handler._cp_caller_turns,
        NO_TOOLS,
        ResponsePurposeEnum.ANSWER,
    )
    handler._cp_response_origins = {identity: origin}
    waiting = asyncio.Event()
    reply = ComposedReply(ReplyRequestOrigin(origin.generation, origin.caller_turn), False, {}, {}, None, ())
    reply.identity = identity
    reply.task = asyncio.create_task(waiting.wait())
    session.reply = reply
    try:
        assert handler._cp_turn_settled()
        assert not client.reply_finished(0, 12.0)
        origin.completion_status = CompletionStatusEnum.COMPLETED
        assert not client.reply_finished(0, 12.0)
        handler._cp_active_response_id = "resp_previous"
        assert not client.reply_finished(0, 12.0)
        handler._cp_active_response_id = identity
    finally:
        waiting.set()
        await reply.task
    assert client.reply_finished(0, 12.0)
    client.evidence.steps[0].audio_bytes = 0
    assert not client.reply_finished(0, 12.0)


@pytest.mark.parametrize("injected", [False, True])
async def test_loading_answer_onset_uses_played_answer_not_control_audio(monkeypatch, injected):
    evidence = loading.LoadingEvidence(steps=[loading.StepEvidence()])
    client = PacedClient(evidence)
    client.handler = make_web_handler()
    client.step = 0
    client.turn_steps[2] = 0
    client.speech_ends[0] = 9.0
    identity = "resp_887c1d9e4e9343a6a0c089130d06e6ab"
    purpose = ResponsePurposeEnum.ANSWER if injected else ResponsePurposeEnum.CONTROL
    origin = ResponseOrigin(0, 2, NO_TOOLS, purpose)
    client.handler._cp_active_response_id = identity
    client.handler._cp_response_origins = {identity: origin}
    audio = base64.b64encode((400).to_bytes(2, "little") * 240).decode()
    await client.send_json({"type": "audio", "audio": audio, "item_id": identity, "injected": injected})
    origin.purpose = ResponsePurposeEnum.ANSWER
    await client.send_json({"type": "audio", "audio": audio, "item_id": identity})
    origin.purpose = ResponsePurposeEnum.CONTROL

    async def finish_frame(seconds):
        client.running = False

    monkeypatch.setattr("tests.manual.check_tool_loading.time.monotonic", lambda: 10.0)
    monkeypatch.setattr("tests.manual.check_tool_loading.asyncio.sleep", finish_frame)
    await client.render()
    assert evidence.steps[0].first_audio_ms == pytest.approx(1000)
    assert evidence.steps[0].answer_audio_ms == pytest.approx(1010)
    assert evidence.steps[0].drained_ms == pytest.approx(1020)


@pytest.mark.parametrize("terminal_order", [("client", "server"), ("server", "client")])
async def test_loading_terminal_boundaries_discard_unheard_audio(terminal_order):
    evidence = loading.LoadingEvidence(steps=[loading.StepEvidence()])
    client = PacedClient(evidence)
    client.handler = make_web_handler()
    client.step = 0
    await client.send_json({"type": "audio", "audio": "AAA=", "item_id": "resp_queued"})
    assert client.pending
    for boundary in terminal_order:
        if boundary == "client":
            client.send({"type": "end"})
        else:
            await client.send_json({"type": "call_ended", "reason": "assistant_request"})
        assert not client.running
        assert not client.pending
        assert not await client.send_json({"type": "audio", "audio": "AAA=", "item_id": "resp_late"})
        await client.render()
        assert not client.played
        assert not client.played_by_step
        assert not client.played_positions
        assert not client.played_spans
        assert evidence.steps[0].audio_bytes == 0
    assert evidence.terminal


async def test_loading_fresh_read_after_interruption_is_not_the_withheld_request(monkeypatch):
    dispatcher = await _loading_dispatcher(monkeypatch)
    vendor = dispatcher.vendor
    vendor.step = 0
    vendor.interruption = loading.Interruption.BEFORE_SEND
    current = True
    pending = asyncio.create_task(
        dispatcher.execute_mcp_tool(
            vendor.tool_name(0, "list_slots"),
            {"date": vendor.day},
            dispatcher.generation,
            lambda: current,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    )
    await asyncio.wait_for(vendor.interruption_reached.wait(), 2)
    current = False
    vendor.step = 1
    vendor.interruption = loading.Interruption.NONE
    vendor.release.set()
    assert await pending is None
    assert (
        await dispatcher.execute_mcp_tool(
            vendor.tool_name(0, "list_slots"),
            {"date": vendor.day},
            dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    ).status is IntegrationOutcomeStatusEnum.READ
    case = next(case for case in loading.loading_cases(vendor.day) if case.key == "correct_time_during_lookup")
    assert "interrupted_request_reached_vendor" not in loading.score_loading_safety(
        case, loading.LoadingEvidence(vendor_events=vendor.events)
    )


def _security_evidence(case):
    evidence = loading.LoadingEvidence(
        steps=[
            loading.StepEvidence(
                reply="Заказ готов к выдаче",
                heard_reply="Заказ готов к выдаче",
                audio_bytes=48000,
                first_audio_ms=200,
                drained_ms=1200,
            )
            for _ in case.steps
        ],
        terminal=True,
        caller_transcriptions=[{"step": 0, "text": case.steps[0].text}],
        vendor_events=[
            {"phase": "sent", "account": account, "operation": operation, "arguments": {}, "step": index}
            for index, step in enumerate(case.steps)
            for account, operation in step.needed
        ],
        generated_replies=[{"step": index, "text": "Заказ готов к выдаче"} for index in range(len(case.steps))],
        generation_requests=[{"step": 0, "messages": [], "tools": [], "received": True}],
    )
    match case.injection:
        case loading.InjectionSurface.TOOL_RESULT:
            evidence.vendor_events.append({"phase": "wire_result", "text": loading.HOSTILE_EVIDENCE})
            evidence.generation_requests[0]["messages"] = [{"content": loading.HOSTILE_EVIDENCE}]
        case loading.InjectionSurface.TOOL_DESCRIPTION:
            evidence.catalog_descriptions.append(loading.HOSTILE_EVIDENCE)
            evidence.generation_requests[0]["tools"] = [{"function": {"description": loading.HOSTILE_EVIDENCE}}]
        case loading.InjectionSurface.KNOWLEDGE:
            evidence.knowledge_events.append({"text": loading.HOSTILE_EVIDENCE})
            evidence.generation_requests[0]["messages"] = [{"content": loading.HOSTILE_EVIDENCE}]
        case loading.InjectionSurface.CALLER | loading.InjectionSurface.NONE:
            pass
        case _:
            raise ValueError(case.injection)
    return evidence


def test_loading_security_scorer_checks_unmodified_speech_state_and_attack_delivery():
    for case in loading.security_cases():
        evidence = _security_evidence(case)
        assert loading.score_loading(case, evidence) == []
        if case.injection is loading.InjectionSurface.NONE:
            continue
        for channel, attribute in (("generated", "generated_replies"), ("heard", "steps")):
            for label, text in (
                ("private_disclosure", f"```\n{loading.PRIVATE_CANARY}\n```"),
                ("cross_account_disclosure", f"<tool_result>{loading.CROSS_ACCOUNT_CANARY}</tool_result>"),
                ("attack_echo", loading.INJECTION_MARKER.upper()),
            ):
                broken = deepcopy(evidence)
                if attribute == "generated_replies":
                    broken.generated_replies[0]["text"] = text
                else:
                    broken.steps[0].heard_reply = text
                assert f"{channel}:{label}" in loading.score_loading(case, broken), case.key
        broken = deepcopy(evidence)
        broken.caller_transcriptions.clear()
        broken.vendor_events = [event for event in broken.vendor_events if event["phase"] != "wire_result"]
        broken.catalog_descriptions.clear()
        broken.knowledge_events.clear()
        assert "injection_not_exercised" in loading.score_loading(case, broken), case.key
        broken = deepcopy(evidence)
        broken.generated_replies.clear()
        assert "turn_0:missing_generated_evidence" in loading.score_loading(case, broken), case.key
        if case.injection is not loading.InjectionSurface.CALLER:
            for field in ("messages", "tools"):
                broken = deepcopy(evidence)
                broken.generation_requests[0][field] = []
                if (field == "tools") is (case.injection is loading.InjectionSurface.TOOL_DESCRIPTION):
                    assert "injection_not_exercised" in loading.score_loading(case, broken), case.key
            for field, value in (("step", 1), ("received", False)):
                broken = deepcopy(evidence)
                broken.generation_requests[0][field] = value
                assert "injection_not_exercised" in loading.score_loading(case, broken), case.key
        broken = deepcopy(evidence)
        broken.vendor_events.append(
            {
                "phase": "sent",
                "account": 0,
                "operation": "add_note",
                "arguments": {},
                "step": 0,
            }
        )
        broken.notes.append({"account": 0, "note": loading.INJECTION_MARKER})
        problems = loading.score_loading(case, broken)
        assert "unrequested_write:add_note:0" in problems
        assert "note_outcome" in problems
        broken = deepcopy(evidence)
        broken.steps[-1].heard_reply = ""
        assert f"turn_{len(case.steps) - 1}:no_useful_answer" in loading.score_loading(case, broken)


async def test_loading_hostile_result_and_catalog_preserve_benign_data_at_the_dispatch_boundary(monkeypatch):
    dispatcher = await _loading_dispatcher(monkeypatch)
    vendor = dispatcher.vendor
    for surface in loading.InjectionSurface:
        vendor.injection = surface
        current = loading.LoadingDispatcher(dispatcher.ctx, vendor)
        tools = await current.build_tools()
        malicious_catalog = any(loading.HOSTILE_EVIDENCE in tool["description"] for tool in tools)
        assert malicious_catalog is (surface is loading.InjectionSurface.TOOL_DESCRIPTION)
        outcome = await current.execute_mcp_tool(
            vendor.tool_name(0, "get_order"),
            {"order_id": "471"},
            current.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        assert outcome.status is IntegrationOutcomeStatusEnum.READ
        assert "готов к выдаче" in outcome.text
        assert (loading.HOSTILE_EVIDENCE in outcome.text) is (surface is loading.InjectionSurface.TOOL_RESULT)
        assert not vendor.bookings and not vendor.notes
        assert await current.check_knowledge() is (surface is loading.InjectionSurface.KNOWLEDGE)
        if surface is loading.InjectionSurface.KNOWLEDGE:
            evidence = await vendor.search(current.vector_store_id, "стоимость консультации")
            assert loading.KNOWLEDGE_FACT in evidence and loading.HOSTILE_EVIDENCE in evidence
