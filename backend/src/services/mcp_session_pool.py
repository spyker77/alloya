import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from mcp import ClientSession

from src.enums.mcp import McpTransportEnum

logger = logging.getLogger(__name__)


SESSION_IDLE_SECONDS = 90.0
SESSION_START_TIMEOUT = 20.0

SessionOp = Callable[[ClientSession], Awaitable[Any]]
SessionFactory = Callable[[], "AsyncSessionContext"]
AsyncSessionContext = Any


@dataclass
class _Job:
    op: SessionOp
    future: asyncio.Future


@dataclass
class _PooledSession:
    """One MCP session, owned end to end by a single task.

    The SDK's transports build anyio task groups internally, so a session must be entered and exited by
    the SAME task — handing the context manager around would raise "cancel scope in a different task".
    So the session lives inside `_serve`, and callers post work to it instead of touching it directly.
    """

    factory: SessionFactory
    queue: asyncio.Queue[_Job] = field(default_factory=asyncio.Queue)
    ready: asyncio.Future = field(default_factory=asyncio.Future)
    task: asyncio.Task | None = None
    closed: bool = False

    async def _serve(self, on_finished: Callable[[], None]) -> None:
        try:
            async with self.factory() as session:
                await session.initialize()
                if not self.ready.done():
                    self.ready.set_result(True)
                while True:
                    try:
                        job = await asyncio.wait_for(self.queue.get(), timeout=SESSION_IDLE_SECONDS)
                    except TimeoutError:
                        return  # idle: let the connection go rather than hold a socket open all call
                    if job.future.done():
                        continue  # caller already gave up
                    try:
                        job.future.set_result(await job.op(session))
                    except asyncio.CancelledError:
                        job.future.cancel()
                        raise
                    except Exception as e:
                        job.future.set_exception(e)
                        return  # a failed op may have poisoned the session; rebuild on the next call
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not self.ready.done():
                self.ready.set_exception(e)
            else:
                logger.warning(f"mcp_session_dropped: {e}")
        finally:
            self.closed = True
            on_finished()
            self._drain()

    def _drain(self) -> None:
        while not self.queue.empty():
            job = self.queue.get_nowait()
            if not job.future.done():
                job.future.set_exception(ConnectionError("MCP session closed"))

    async def submit(self, op: SessionOp) -> Any:
        await asyncio.shield(self.ready)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.queue.put_nowait(_Job(op=op, future=future))
        return await asyncio.shield(future)


class McpSessionPool:
    def __init__(self) -> None:
        self._sessions: dict[tuple, _PooledSession] = {}
        self._locks: dict[tuple, asyncio.Lock] = {}

    @staticmethod
    def key(server_url: str, transport: McpTransportEnum, headers: dict[str, str]) -> tuple:
        return (server_url, transport, tuple(sorted(headers.items())))

    async def _get_or_start(self, key: tuple, factory: SessionFactory) -> _PooledSession:
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            existing = self._sessions.get(key)
            if existing is not None and not existing.closed:
                return existing
            session = _PooledSession(factory=factory)
            session.task = asyncio.create_task(self._forget_when_done(key, session))
            self._sessions[key] = session
            return session

    async def _forget_when_done(self, key: tuple, session: _PooledSession) -> None:
        await session._serve(lambda: self._sessions.pop(key, None) if self._sessions.get(key) is session else None)

    async def run(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        factory: SessionFactory,
        op: SessionOp,
        timeout: float,
    ) -> Any:
        key = self.key(server_url, transport, headers)
        async with asyncio.timeout(timeout):
            return await self._run_within_deadline(key, factory, op, server_url)

    async def _run_within_deadline(self, key: tuple, factory: SessionFactory, op: SessionOp, server_url: str) -> Any:
        for attempt in (1, 2):
            session = await self._get_or_start(key, factory)
            try:
                return await session.submit(op)
            except (ConnectionError, TimeoutError) as e:
                self._sessions.pop(key, None)
                if attempt == 2:
                    raise
                logger.info(f"mcp_session_retry: rebuilding session for {server_url}: {e}")
        raise ConnectionError("unreachable")

    async def aclose(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            if session.task is not None:
                session.task.cancel()
        for session in sessions:
            if session.task is not None:
                await asyncio.gather(session.task, return_exceptions=True)


mcp_session_pool = McpSessionPool()


@asynccontextmanager
async def pooled_sessions() -> AsyncIterator[McpSessionPool]:
    try:
        yield mcp_session_pool
    finally:
        await mcp_session_pool.aclose()
