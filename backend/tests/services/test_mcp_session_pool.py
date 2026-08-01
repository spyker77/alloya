import asyncio
from contextlib import asynccontextmanager

import pytest

from src.enums.mcp import McpTransportEnum
from src.services import mcp_session_pool as pool_module
from src.services.mcp_session_pool import McpSessionPool

URL = "https://mcp.example.com/mcp"
TRANSPORT = McpTransportEnum.STREAMABLE_HTTP


class _FakeSession:
    def __init__(self, log: list[str], fail_on_call: bool = False) -> None:
        self.log = log
        self.fail_on_call = fail_on_call

    async def initialize(self) -> None:
        self.log.append("initialize")

    async def work(self) -> str:
        if self.fail_on_call:
            raise ConnectionError("socket went away")
        self.log.append("work")
        return "ok"


def _factory(log: list[str], sessions: list[_FakeSession] | None = None):
    @asynccontextmanager
    async def open_session():
        session = sessions.pop(0) if sessions else _FakeSession(log)
        log.append("open")
        try:
            yield session
        finally:
            log.append("close")

    return open_session


async def _run(pool: McpSessionPool, log: list[str], headers=None, sessions=None, timeout: float = 5.0):
    return await pool.run(URL, TRANSPORT, headers or {}, _factory(log, sessions), lambda s: s.work(), timeout)


async def test_the_handshake_is_paid_once_across_many_calls():
    pool = McpSessionPool()
    log: list[str] = []
    try:
        for _ in range(3):
            assert await _run(pool, log) == "ok"
    finally:
        await pool.aclose()

    assert log.count("initialize") == 1
    assert log.count("open") == 1
    assert log.count("work") == 3


async def test_a_dead_session_is_rebuilt_instead_of_failing_the_caller():
    pool = McpSessionPool()
    log: list[str] = []
    sessions = [_FakeSession(log, fail_on_call=True), _FakeSession(log)]
    try:
        assert await _run(pool, log, sessions=sessions) == "ok"
    finally:
        await pool.aclose()

    assert log.count("initialize") == 2  # first session poisoned, second one built and used


async def test_a_second_failure_is_not_retried_forever():
    pool = McpSessionPool()
    log: list[str] = []
    sessions = [_FakeSession(log, fail_on_call=True) for _ in range(4)]
    try:
        with pytest.raises(ConnectionError):
            await _run(pool, log, sessions=sessions)
    finally:
        await pool.aclose()

    assert log.count("initialize") == 2  # one retry, then the error reaches the caller


async def test_different_credentials_never_share_a_session():
    pool = McpSessionPool()
    log: list[str] = []
    try:
        await _run(pool, log, headers={"X-Auth-Token": "tenant-a"})
        await _run(pool, log, headers={"X-Auth-Token": "tenant-b"})
    finally:
        await pool.aclose()

    assert log.count("initialize") == 2
    assert pool.key(URL, TRANSPORT, {"X-Auth-Token": "a"}) != pool.key(URL, TRANSPORT, {"X-Auth-Token": "b"})


async def test_header_order_does_not_fork_the_session():
    pool = McpSessionPool()
    log: list[str] = []
    try:
        await _run(pool, log, headers={"A": "1", "B": "2"})
        await _run(pool, log, headers={"B": "2", "A": "1"})
    finally:
        await pool.aclose()

    assert log.count("initialize") == 1


async def test_an_idle_session_is_released(monkeypatch):
    monkeypatch.setattr(pool_module, "SESSION_IDLE_SECONDS", 0.05)
    pool = McpSessionPool()
    log: list[str] = []
    try:
        await _run(pool, log)
        await asyncio.sleep(0.25)
        assert log.count("close") == 1
        await _run(pool, log)  # still usable afterwards
    finally:
        await pool.aclose()

    assert log.count("initialize") == 2


async def test_a_failed_handshake_reaches_the_caller():
    pool = McpSessionPool()

    @asynccontextmanager
    async def broken():
        raise ConnectionError("tls handshake failed")
        yield  # pragma: no cover

    try:
        with pytest.raises(ConnectionError):
            await pool.run(URL, TRANSPORT, {}, lambda: broken(), lambda s: s.work(), 5.0)
    finally:
        await pool.aclose()


async def test_aclose_shuts_every_session_down():
    pool = McpSessionPool()
    log: list[str] = []
    await _run(pool, log)
    await _run(pool, log, headers={"X": "other"})

    await pool.aclose()

    assert log.count("close") == 2
    assert pool._sessions == {}


async def test_one_deadline_covers_session_start_the_call_and_the_retry():
    pool = McpSessionPool()

    @asynccontextmanager
    async def never_ready():
        await asyncio.sleep(30)
        yield  # pragma: no cover

    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with pytest.raises(TimeoutError):
            await pool.run(URL, TRANSPORT, {}, lambda: never_ready(), lambda s: s.work(), 0.3)
    finally:
        await pool.aclose()

    assert loop.time() - started < 2.0, "the caller's deadline did not bound session startup"


async def test_the_deadline_is_not_restarted_by_the_retry():
    pool = McpSessionPool()
    log: list[str] = []

    class _SlowFailSession(_FakeSession):
        async def work(self):
            await asyncio.sleep(0.4)
            raise ConnectionError("dropped")

    sessions = [_SlowFailSession(log), _SlowFailSession(log)]
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with pytest.raises((TimeoutError, ConnectionError)):
            await _run(pool, log, sessions=sessions, timeout=0.5)
    finally:
        await pool.aclose()

    # Two 0.4s attempts would be 0.8s if the retry got a fresh budget.
    assert loop.time() - started < 0.75
