import asyncio
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.write_ledger import (
    MAX_UNKNOWN_CALLS_PER_CALL,
    MAX_WRITES_PER_CALL,
    UNCONFIRMED_WRITE_MESSAGE,
    WriteLedger,
    write_key,
)
from src.integrations import registry
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationOutcome, IntegrationTransientError
from src.integrations.bitrix24 import provider as bitrix24_provider
from src.integrations.yclients import provider as yclients_provider
from tests.handlers._tool_catalog import offer_integrations

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"
BOOK = "yclients_book_appointment"
BOOK_ARGS = {
    "service_id": 42,
    "datetime": "2026-05-01T11:00:00",
    "phone": "+79991234567",
    "fullname": "Иван Иванов",
}


def _read_back_transcript() -> list[MessageInput]:
    return [
        MessageInput(
            speaker=SpeakerEnum.ASSISTANT,
            content="Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?",
        )
    ]


async def _dispatcher(assistant_config_factory, monkeypatch) -> ToolDispatcher:
    ctx = ToolContext(
        caller_direction=None, assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="test"
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=_read_back_transcript())
    await offer_integrations(dispatcher, yclients_provider.SPEC.tools, monkeypatch)
    return dispatcher


def _offer_unannotated_mcp_tool(dispatcher: ToolDispatcher, name: str, argument: str) -> None:
    dispatcher.offered_tools[name] = {
        "type": "function",
        "name": name,
        "description": "Инструмент MCP без аннотации записи",
        "parameters": {
            "type": "object",
            "properties": {argument: {"type": "integer"}},
            "required": [argument],
            "additionalProperties": False,
        },
    }
    classification = classify_tools(list(dispatcher.offered_tools.values()))
    dispatcher.write_tools = classification.writes
    dispatcher.unknown_tools = classification.unknown
    assert name in classification.writes
    assert name in classification.unknown


def test_argument_order_does_not_fork_the_identity_of_one_request():
    assert write_key(BOOK, {"a": 1, "b": 2}, "account-a") == write_key(BOOK, {"b": 2, "a": 1}, "account-a")
    assert write_key(BOOK, {"a": 1}, "account-a") != write_key(BOOK, {"a": 2}, "account-a")
    assert write_key("other_tool", {"a": 1}, "account-a") != write_key(BOOK, {"a": 1}, "account-a")


async def test_a_write_that_did_not_happen_gives_its_budget_back():
    ledger = WriteLedger()
    for _ in range(10):
        key = write_key("yclients_book_appointment", {"n": 1}, "account-a")
        ledger.reserve(key, True)
        ledger.settle(key, IntegrationOutcome.declined("Это время уже заняли."))
    assert ledger.writes == 0
    assert ledger.at_cap(True) is False


async def test_an_identical_repeat_does_not_reach_the_vendor_twice(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    booked = IntegrationOutcome.written("Запись подтверждена. Номер брони: 9999.", "9999")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=booked)) as vendor:
        first = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        second = await dispatcher.execute_integration_tool(
            BOOK,
            dict(reversed(list(BOOK_ARGS.items()))),
            dispatcher.generation,
            lambda: True,
        )

    assert vendor.await_count == 1
    assert first == second == booked
    assert dispatcher.ledger.writes == 1


async def test_a_different_request_is_not_treated_as_a_repeat(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    booked = IntegrationOutcome.written("Запись подтверждена.", "1")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=booked)) as vendor:
        await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        dispatcher.transcript.append(
            MessageInput(
                speaker=SpeakerEnum.ASSISTANT,
                content="Тогда переношу на 12:00, телефон 999 123 45 67.",
            )
        )
        await dispatcher.execute_integration_tool(
            BOOK,
            {**BOOK_ARGS, "datetime": "2026-05-01T12:00:00"},
            dispatcher.generation,
            lambda: True,
        )

    assert vendor.await_count == 2


async def test_a_failed_write_can_be_retried(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    results = [IntegrationOutcome.declined("Сервис временно недоступен."), IntegrationOutcome.written("Готово.", "7")]

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=results)) as vendor:
        await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        second = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert vendor.await_count == 2
    assert second.wrote is True


async def test_the_cap_stops_a_runaway_before_it_reaches_the_customers_system(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    outcomes = [
        IntegrationOutcome.written("Запись подтверждена", "1"),
        IntegrationOutcome.accepted("Запрос принят", "2"),
        IntegrationOutcome.unknown("Подтверждение не получено", "3"),
    ]

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=outcomes)) as vendor:
        results = [
            await dispatcher.execute_integration_tool(
                BOOK,
                {**BOOK_ARGS, "service_id": i},
                dispatcher.generation,
                lambda: True,
            )
            for i in range(MAX_WRITES_PER_CALL + 2)
        ]

    assert vendor.await_count == MAX_WRITES_PER_CALL
    assert [r.status for r in results[:MAX_WRITES_PER_CALL]] == [outcome.status for outcome in outcomes]
    assert dispatcher.ledger.writes == MAX_WRITES_PER_CALL
    for refused in results[MAX_WRITES_PER_CALL:]:
        assert refused.wrote is False
        assert "лимит" in refused.text.lower()
        assert "остальное сделает" not in refused.text
        assert "сделано максимум" not in refused.text


async def test_the_cap_does_not_block_reads(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.ledger.writes = MAX_WRITES_PER_CALL
    looked_up = IntegrationOutcome.read("Свободные слоты: 11:00, 12:00")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=looked_up)) as vendor:
        out = await dispatcher.execute_integration_tool(
            "yclients_find_available_slots",
            {"service_id": 42, "date": "2026-05-01"},
            dispatcher.generation,
            lambda: True,
        )

    assert vendor.await_count == 1
    assert "11:00" in out.text


@pytest.mark.parametrize("unannotated", [True, False])
def test_an_mcp_tool_without_a_write_annotation_counts_against_the_cap(unannotated):
    tool = {"name": "mcp_abcd1234_do_thing"}
    if not unannotated:
        tool["writes_external"] = False
    names = classify_tools([tool]).writes
    assert ("mcp_abcd1234_do_thing" in names) is unannotated


async def test_two_concurrent_identical_calls_write_once(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    release = asyncio.Event()

    async def slow_book(**_kwargs):
        await release.wait()
        return IntegrationOutcome.written("Запись подтверждена. Номер брони: 9999.", "9999")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=slow_book)) as vendor:
        both = asyncio.gather(
            dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True),
            dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True),
        )
        await asyncio.sleep(0)
        release.set()
        first, second = await both

    assert vendor.await_count == 1
    assert first.text == second.text
    assert dispatcher.ledger.writes == 1


async def test_a_concurrent_duplicate_of_a_failed_write_is_not_left_hanging(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    release = asyncio.Event()

    async def slow_boom(**_kwargs):
        await release.wait()
        raise RuntimeError("vendor exploded")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=slow_boom)):
        both = asyncio.gather(
            dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True),
            dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True),
        )
        await asyncio.sleep(0)
        release.set()
        first, second = await both

    assert first.wrote is False and second.wrote is False
    assert dispatcher.ledger.writes == 0


LOOKUP = "yclients_find_my_appointment"


async def _dispatcher_with_caller(assistant_config_factory, caller_phone: str | None, monkeypatch) -> ToolDispatcher:
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="test",
        caller_phone=caller_phone,
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=_read_back_transcript())
    await offer_integrations(dispatcher, yclients_provider.SPEC.tools, monkeypatch)
    return dispatcher


async def test_the_caller_number_is_filled_in_when_the_model_omits_it(
    assistant_config_factory,
    monkeypatch,
    clean_integration_registry,
):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _dispatcher_with_caller(assistant_config_factory, "+79991234567", monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.read("ok")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)):
        await dispatcher.execute_integration_tool(LOOKUP, {}, dispatcher.generation, lambda: True)

    assert seen["arguments"]["phone"] == "+79991234567"


async def test_a_number_the_model_supplied_is_never_overridden(
    assistant_config_factory,
    clean_integration_registry,
    monkeypatch,
):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _dispatcher_with_caller(assistant_config_factory, "+79991234567", monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.read("ok")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)):
        await dispatcher.execute_integration_tool(
            LOOKUP,
            {"phone": "+79990000000"},
            dispatcher.generation,
            lambda: True,
        )

    assert seen["arguments"]["phone"] == "+79990000000"


async def test_a_tool_without_a_phone_parameter_is_left_alone(
    assistant_config_factory,
    clean_integration_registry,
    monkeypatch,
):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _dispatcher_with_caller(assistant_config_factory, "+79991234567", monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.read("ok")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)):
        await dispatcher.execute_integration_tool(
            "yclients_search_services",
            {"query": "стрижка"},
            dispatcher.generation,
            lambda: True,
        )

    assert "phone" not in seen["arguments"]


async def test_the_browser_leg_has_no_number_to_inject(
    assistant_config_factory,
    clean_integration_registry,
    monkeypatch,
):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _dispatcher_with_caller(assistant_config_factory, None, monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.read("ok")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)) as vendor:
        outcome = await dispatcher.execute_integration_tool(LOOKUP, {}, dispatcher.generation, lambda: True)

    vendor.assert_not_awaited()
    assert outcome.status is IntegrationOutcomeStatusEnum.DECLINED
    assert seen == {}


async def _playground_dispatcher(assistant_config_factory, monkeypatch) -> ToolDispatcher:
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="test",
        caller_phone=None,
        test_mode=True,
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=_read_back_transcript())
    await offer_integrations(
        dispatcher, [tool for spec in registry.PROVIDERS.values() for tool in spec.tools], monkeypatch
    )
    return dispatcher


async def test_a_playground_write_is_real_but_marked(assistant_config_factory, clean_integration_registry, monkeypatch):
    registry.register(bitrix24_provider.SPEC)
    dispatcher = await _playground_dispatcher(assistant_config_factory, monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.written("Лид создан.", "1")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)):
        out = await dispatcher.execute_integration_tool(
            "bitrix24_create_lead",
            {
                "title": "Запрос на услугу",
                "name": "Иван",
                "phone": "+79991234567",
            },
            dispatcher.generation,
            lambda: True,
        )

    assert seen["arguments"]["title"].startswith("[ТЕСТ]")
    assert seen["arguments"]["name"] == "Иван"
    assert out.wrote is True


async def test_a_playground_call_cannot_cancel_a_real_appointment(
    assistant_config_factory,
    clean_integration_registry,
    monkeypatch,
):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _playground_dispatcher(assistant_config_factory, monkeypatch)

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock()) as vendor:
        out = await dispatcher.execute_integration_tool(
            "yclients_cancel_appointment",
            {"record_id": 9999},
            dispatcher.generation,
            lambda: True,
        )

    vendor.assert_not_awaited()
    assert out.wrote is False
    assert "тестовый" in out.text.lower()


async def test_a_real_call_still_cancels(assistant_config_factory, clean_integration_registry, monkeypatch):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _dispatcher_with_caller(assistant_config_factory, "+79991234567", monkeypatch)

    with patch(
        f"{DISPATCH_MODULE}.dispatch_integration_tool",
        new=AsyncMock(return_value=IntegrationOutcome.written("Запись отменена.", "9999")),
    ) as vendor:
        out = await dispatcher.execute_integration_tool(
            "yclients_cancel_appointment",
            {"record_id": 9999},
            dispatcher.generation,
            lambda: True,
        )

    vendor.assert_awaited_once()
    assert out.wrote is True


async def test_a_playground_read_is_untouched(assistant_config_factory, clean_integration_registry, monkeypatch):
    registry.register(yclients_provider.SPEC)
    dispatcher = await _playground_dispatcher(assistant_config_factory, monkeypatch)
    seen: dict = {}

    async def capture(**kwargs):
        seen.update(kwargs)
        return IntegrationOutcome.read("Услуги: …")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=capture)):
        await dispatcher.execute_integration_tool(
            "yclients_search_services",
            {"query": "стрижка"},
            dispatcher.generation,
            lambda: True,
        )

    assert seen["arguments"]["query"] == "стрижка"


async def test_a_transient_integration_write_is_not_retried_into_a_double_write(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)

    with patch(
        f"{DISPATCH_MODULE}.dispatch_integration_tool",
        new=AsyncMock(side_effect=IntegrationTransientError("504 from vendor")),
    ) as vendor:
        first = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        second = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert vendor.await_count == 1
    assert first.text == second.text
    assert first.wrote is False
    assert dispatcher.ledger.writes == 1


async def test_a_transient_integration_read_may_still_be_retried(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)

    with patch(
        f"{DISPATCH_MODULE}.dispatch_integration_tool",
        new=AsyncMock(side_effect=IntegrationTransientError("504 from vendor")),
    ) as vendor:
        await dispatcher.execute_integration_tool(
            LOOKUP,
            {"phone": BOOK_ARGS["phone"]},
            dispatcher.generation,
            lambda: True,
        )
        await dispatcher.execute_integration_tool(
            LOOKUP,
            {"phone": BOOK_ARGS["phone"]},
            dispatcher.generation,
            lambda: True,
        )

    assert vendor.await_count == 2


async def test_the_ledger_survives_a_handoff(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    booked = IntegrationOutcome.written("Запись подтверждена.", "9999")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=booked)) as vendor:
        first = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        dispatcher.retarget(
            ToolContext(
                caller_direction=None,
                assistant_config=assistant_config_factory(),
                assistant_id=uuid4(),
                session_id="test",
            )
        )
        await offer_integrations(dispatcher, yclients_provider.SPEC.tools, monkeypatch)
        second = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert vendor.await_count == 1
    assert first == second == booked
    assert dispatcher.ledger.writes == 1


async def test_a_handoff_drops_the_previous_assistants_knowledge(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.knowledge_checked = True
    dispatcher.has_knowledge = True
    dispatcher.vector_store_id = "vs_previous"
    target = assistant_config_factory()

    dispatcher.retarget(
        ToolContext(
            caller_direction=None,
            assistant_config=target,
            assistant_id=uuid4(),
            session_id="test",
        )
    )

    assert dispatcher.knowledge_checked is False
    assert dispatcher.has_knowledge is False
    assert dispatcher.vector_store_id is None
    assert dispatcher.ctx.assistant_config is target


async def test_a_handoff_revokes_previous_tools_until_the_new_catalogue_is_built(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    assert BOOK in dispatcher.offered_tools

    dispatcher.retarget(
        ToolContext(
            caller_direction=None,
            assistant_config=assistant_config_factory(),
            assistant_id=uuid4(),
            session_id="test",
        )
    )

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock()) as vendor:
        outcome = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
    vendor.assert_not_awaited()
    assert outcome is None
    assert not dispatcher.offered_tools
    assert not dispatcher.write_tools


async def test_an_unannotated_mcp_read_does_not_spend_the_write_budget(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    unknown = "mcp_abcd1234_search"
    _offer_unannotated_mcp_tool(dispatcher, unknown, "q")

    for n in range(MAX_WRITES_PER_CALL + 2):
        _key, blocked, reserved = await dispatcher._guard_write(unknown, {"q": n}, frozenset(), "account-a")
        assert blocked is None
        assert reserved is True
        dispatcher.ledger.settle(_key, IntegrationOutcome.written("ok"))
        dispatcher.active_tool_calls -= 1

    assert dispatcher.ledger.writes == 0
    assert dispatcher.ledger.at_cap(True) is False
    assert dispatcher.ledger.unknown_calls == MAX_WRITES_PER_CALL + 2
    assert dispatcher.active_tool_calls == 0


async def test_an_unannotated_tool_is_still_bounded(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    unknown = "mcp_abcd1234_do_something"
    _offer_unannotated_mcp_tool(dispatcher, unknown, "n")

    refused = 0
    for n in range(MAX_UNKNOWN_CALLS_PER_CALL + 3):
        key, blocked, reserved = await dispatcher._guard_write(unknown, {"n": n}, frozenset(), "account-a")
        if blocked is not None:
            refused += 1
        elif reserved:
            dispatcher.ledger.settle(key, IntegrationOutcome.written("ok"))
            dispatcher.active_tool_calls -= 1

    assert refused == 3
    assert dispatcher.ledger.unknown_calls == MAX_UNKNOWN_CALLS_PER_CALL
    assert dispatcher.active_tool_calls == 0


async def test_a_declared_write_still_caps_at_three(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)

    refused = 0
    for n in range(MAX_WRITES_PER_CALL + 2):
        key, blocked, reserved = await dispatcher._guard_write(BOOK, {"n": n}, frozenset(), "account-a")
        if blocked is not None:
            refused += 1
        elif reserved:
            dispatcher.ledger.settle(key, IntegrationOutcome.written("ok"))
            dispatcher.active_tool_calls -= 1

    assert refused == 2
    assert dispatcher.ledger.writes == MAX_WRITES_PER_CALL
    assert dispatcher.active_tool_calls == 0


async def test_an_unannotated_tool_still_gets_idempotency(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    unknown = "mcp_abcd1234_maybe_writes"
    _offer_unannotated_mcp_tool(dispatcher, unknown, "a")

    key, _blocked, reserved = await dispatcher._guard_write(unknown, {"a": 1}, frozenset(), "account-a")
    assert reserved is True
    dispatcher.ledger.settle(key, IntegrationOutcome.written("Готово."))
    dispatcher.active_tool_calls -= 1

    _key, replay, _reserved = await dispatcher._guard_write(unknown, {"a": 1}, frozenset(), "account-a")
    assert replay.text == "Готово."
    assert _reserved is False
    assert dispatcher.tool_attempts == 1
    assert dispatcher.active_tool_calls == 0


async def test_the_cap_message_for_a_read_does_not_promise_an_operator(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    unknown = "mcp_abcd1234_search"
    _offer_unannotated_mcp_tool(dispatcher, unknown, "n")

    for n in range(MAX_UNKNOWN_CALLS_PER_CALL):
        key, blocked, reserved = await dispatcher._guard_write(unknown, {"n": n}, frozenset(), "account-a")
        assert blocked is None
        assert reserved is True
        dispatcher.ledger.settle(key, IntegrationOutcome.written("ok"))
        dispatcher.active_tool_calls -= 1
    _key, blocked, _r = await dispatcher._guard_write(
        unknown,
        {"n": MAX_UNKNOWN_CALLS_PER_CALL},
        frozenset(),
        "account-a",
    )

    assert blocked is not None
    assert "оператор" not in blocked.text.lower()
    assert dispatcher.ledger.unknown_calls == MAX_UNKNOWN_CALLS_PER_CALL
    assert dispatcher.active_tool_calls == 0


async def test_a_write_is_refused_until_the_number_has_been_said_out_loud(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.transcript.clear()

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock()) as vendor:
        out = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert vendor.await_count == 0
    assert "повтори" in out.text
    assert out.wrote is False


async def test_refusing_for_a_missing_read_back_costs_no_budget(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.transcript.clear()

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock()) as vendor:
        refused = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        assert vendor.await_count == 0
        assert dispatcher.ledger.writes == 0

        dispatcher.transcript.extend(_read_back_transcript())
        vendor.return_value = IntegrationOutcome.written("Готово.", "1")
        out = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert "повтори" in refused.text
    assert vendor.await_count == 1
    assert out.wrote is True


async def test_a_read_only_tool_is_never_gated_on_read_back(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.transcript.clear()
    looked_up = IntegrationOutcome.read("Свободно: 11:00")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=looked_up)) as vendor:
        out = await dispatcher.execute_integration_tool(
            "yclients_find_available_slots",
            {"service_id": 42, "date": "2026-05-01"},
            dispatcher.generation,
            lambda: True,
        )

    assert vendor.await_count == 1
    assert "11:00" in out.text


async def test_the_read_back_gate_nudges_once_and_then_gets_out_of_the_way(
    assistant_config_factory,
    monkeypatch,
    yclients_spec_factory,
    clean_integration_registry,
):
    integration_registry.register(yclients_spec_factory())
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    dispatcher.transcript.clear()
    booked = IntegrationOutcome.written("Готово.", "1")

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value=booked)) as vendor:
        first = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)
        assert vendor.await_count == 0 and "повтори" in first.text

        second = await dispatcher.execute_integration_tool(BOOK, BOOK_ARGS, dispatcher.generation, lambda: True)

    assert vendor.await_count == 1
    assert second.wrote is True


async def test_a_declared_write_survives_build_tools_as_a_declared_write(assistant_config_factory):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="wiring",
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=[])
    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    declared_write = next(t for t in spec.tools if t.writes_external)
    declared_read = next(t for t in spec.tools if not t.writes_external)

    with (
        patch.object(
            ToolDispatcher,
            "_integration_tool_definitions",
            AsyncMock(return_value=[declared_write, declared_read]),
        ),
        patch.object(ToolDispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[])),
        patch.object(ToolDispatcher, "check_knowledge", AsyncMock(return_value=False)),
    ):
        built = await dispatcher.build_tools()

    assert {t["name"] for t in built} == {declared_write.name, declared_read.name}
    assert declared_write.name in dispatcher.write_tools
    assert declared_write.name not in dispatcher.unknown_tools
    assert declared_read.name not in dispatcher.write_tools


async def test_a_duplicate_joining_an_unconfirmed_write_is_not_told_it_succeeded(assistant_config_factory, monkeypatch):
    dispatcher = await _dispatcher(assistant_config_factory, monkeypatch)
    destination = str(dispatcher.integration_targets[BOOK].connection_id)
    key = write_key(BOOK, BOOK_ARGS, destination)
    dispatcher.ledger.reserve(key, True)

    joined = asyncio.create_task(dispatcher._guard_write(BOOK, BOOK_ARGS, frozenset(), destination))
    await asyncio.sleep(0)
    dispatcher.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
    _key, outcome, _reserved = await joined

    assert outcome is not None
    assert outcome.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert outcome.wrote is False


async def test_unknown_cap_message_is_per_call_not_per_tool():
    ledger = WriteLedger(max_unknown=2)
    ledger.reserve(write_key("search", {"q": "a"}, "account-a"), declared_write=False)
    ledger.reserve(write_key("search", {"q": "a2"}, "account-a"), declared_write=False)

    assert ledger.at_cap(False) is True
    message = ledger.cap_message(False)
    assert "инструменты" in message
    assert "Этот инструмент" not in message
