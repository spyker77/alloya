import asyncio

from src.handlers.call_helpers.tool_runner import ToolCallRunner


async def test_a_slow_tool_call_does_not_block_the_caller():
    released = asyncio.Event()
    finished = asyncio.Event()

    async def slow_tool(call: dict) -> None:
        await released.wait()
        finished.set()

    runner = ToolCallRunner(slow_tool, "test", lambda: 0)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await runner.spawn({"name": "book", "call_id": "c1"}, 0)
    assert loop.time() - started < 0.1, "spawn blocked on the tool call"
    assert not finished.is_set()

    released.set()
    await runner.drain()
    assert finished.is_set()


async def test_drain_lets_an_in_flight_write_finish_rather_than_cancelling_it():
    landed: list[str] = []

    async def slow_write(call: dict) -> None:
        await asyncio.sleep(0.05)
        landed.append(call["name"])

    runner = ToolCallRunner(slow_write, "test", lambda: 0)
    await runner.spawn({"name": "yclients_book_appointment", "call_id": "c1"}, 0)

    await runner.drain()

    assert landed == ["yclients_book_appointment"]


async def test_drain_does_not_hang_forever_on_a_wedged_tool():
    async def wedged(call: dict) -> None:
        await asyncio.sleep(30)

    runner = ToolCallRunner(wedged, "test", lambda: 0)
    await runner.spawn({"name": "stuck", "call_id": "c1"}, 0)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await runner.drain(timeout=0.1)
    assert loop.time() - started < 1.0


async def test_a_failing_tool_does_not_escape_into_the_receive_loop():
    async def boom(call: dict) -> None:
        raise RuntimeError("kaboom")

    runner = ToolCallRunner(boom, "test", lambda: 0)
    await runner.spawn({"name": "bad", "call_id": "c1"}, 0)
    await runner.drain()  # must not raise


async def test_concurrent_tool_calls_all_run():
    seen: list[str] = []

    async def record(call: dict) -> None:
        await asyncio.sleep(0.01)
        seen.append(call["name"])

    runner = ToolCallRunner(record, "test", lambda: 0)
    for name in ("a", "b", "c"):
        await runner.spawn({"name": name, "call_id": name}, 0)

    await runner.drain()

    assert sorted(seen) == ["a", "b", "c"]
