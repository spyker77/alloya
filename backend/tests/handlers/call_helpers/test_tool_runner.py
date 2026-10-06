import asyncio

from src.handlers.call_helpers.tool_runner import MAX_PENDING_TOOL_CALLS, ToolCallRunner


async def test_a_slow_tool_call_does_not_block_the_caller():
    released = asyncio.Event()
    finished = asyncio.Event()

    async def slow_tool(call: dict, is_current) -> None:
        await released.wait()
        finished.set()

    runner = ToolCallRunner(slow_tool, "test", lambda: 0, lambda: lambda: True)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await runner.spawn({"name": "book", "call_id": "c1"}, 0)
    assert loop.time() - started < 0.1
    assert not finished.is_set()

    released.set()
    await runner.drain()
    assert finished.is_set()


async def test_drain_lets_an_in_flight_write_finish_rather_than_cancelling_it():
    landed: list[str] = []

    async def slow_write(call: dict, is_current) -> None:
        await asyncio.sleep(0.05)
        landed.append(call["name"])

    runner = ToolCallRunner(slow_write, "test", lambda: 0, lambda: lambda: True)
    await runner.spawn({"name": "yclients_book_appointment", "call_id": "c1"}, 0)

    await runner.drain()

    assert landed == ["yclients_book_appointment"]


async def test_drain_waits_past_warning_for_outcome_and_accounting(monkeypatch):
    released = asyncio.Event()
    accounting_released = asyncio.Event()
    warned = asyncio.Event()
    settled = asyncio.Event()
    outcomes = []
    accounting = []
    warnings = []

    def warning(message):
        warnings.append(message)
        warned.set()

    monkeypatch.setattr("src.handlers.call_helpers.tool_runner.logger.warning", warning)
    monkeypatch.setattr("src.handlers.call_helpers.tool_runner.TOOL_DRAIN_WARNING_SECONDS", 0)

    async def wedged(call: dict, is_current) -> None:
        await released.wait()
        outcomes.append({"status": "unknown", "external_ref": None})
        settled.set()
        await accounting_released.wait()
        accounting.append({"input_tokens": 120, "output_tokens": 14})

    runner = ToolCallRunner(wedged, "test", lambda: 0, lambda: lambda: True)
    await runner.spawn({"name": "stuck", "call_id": "c1"}, 0)
    drain = asyncio.create_task(runner.drain())
    try:
        async with asyncio.timeout(2):
            await warned.wait()
            assert len(warnings) == 1
            assert not drain.done()
            assert outcomes == accounting == []
            released.set()
            await settled.wait()
            assert outcomes == [{"status": "unknown", "external_ref": None}]
            assert accounting == []
            assert not drain.done()
            accounting_released.set()
            await drain
        assert accounting == [{"input_tokens": 120, "output_tokens": 14}]
        assert not runner.has_in_flight
    finally:
        released.set()
        accounting_released.set()
        await asyncio.gather(drain, return_exceptions=True)
        await runner.drain()


async def test_a_failing_tool_does_not_escape_into_the_receive_loop():
    async def boom(call: dict, is_current) -> None:
        raise RuntimeError("kaboom")

    runner = ToolCallRunner(boom, "test", lambda: 0, lambda: lambda: True)
    await runner.spawn({"name": "bad", "call_id": "c1"}, 0)
    await runner.drain()


async def test_a_cancelled_tool_does_not_cancel_call_finalization():
    async def cancelled(call: dict, is_current) -> None:
        raise asyncio.CancelledError

    runner = ToolCallRunner(cancelled, "test", lambda: 0, lambda: lambda: True)
    await runner.spawn({"name": "cancelled", "call_id": "c1"}, 0)
    await runner.drain()
    assert not runner.has_in_flight


async def test_concurrent_tool_calls_all_run():
    seen: list[str] = []

    async def record(call: dict, is_current) -> None:
        await asyncio.sleep(0.01)
        seen.append(call["name"])

    runner = ToolCallRunner(record, "test", lambda: 0, lambda: lambda: True)
    for name in ("a", "b", "c"):
        await runner.spawn({"name": name, "call_id": name}, 0)

    await runner.drain()

    assert sorted(seen) == ["a", "b", "c"]


async def test_a_duplicate_burst_is_bounded_before_any_pending_work():
    release = asyncio.Event()
    entered = []

    async def blocked(call, is_current):
        entered.append(call["call_id"])
        await release.wait()

    runner = ToolCallRunner(blocked, "test", lambda: 0, lambda: lambda: True)
    try:
        admitted = [await runner.spawn({"name": "book", "call_id": str(i)}, 0) for i in range(65)]
        await asyncio.sleep(0)
        assert sum(admitted) == MAX_PENDING_TOOL_CALLS
        assert len(entered) == MAX_PENDING_TOOL_CALLS
    finally:
        release.set()
        await runner.drain()
    assert await runner.spawn({"name": "read", "call_id": "after-drain"}, 0)
    await runner.drain()
    assert entered[-1] == "after-drain"
