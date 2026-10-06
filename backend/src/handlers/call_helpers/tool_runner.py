import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


TOOL_DRAIN_WARNING_SECONDS = 25.0
MAX_PENDING_TOOL_CALLS = 8


class ToolCallRunner:
    def __init__(
        self,
        dispatch: Callable[[dict, Callable[[], bool]], Awaitable[None]],
        log_id: str,
        current_generation: Callable[[], int],
        capture_current: Callable[[], Callable[[], bool]],
    ) -> None:
        self._dispatch = dispatch
        self._log_id = log_id
        self._current_generation = current_generation
        self._capture_current = capture_current
        self._in_flight: set[asyncio.Task] = set()

    async def spawn(self, call: dict, generation: int) -> bool:
        if len(self._in_flight) >= MAX_PENDING_TOOL_CALLS:
            return False
        task = asyncio.create_task(self._run(call, generation, self._capture_current()))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)
        return True

    @property
    def has_in_flight(self) -> bool:
        return any(not task.done() for task in self._in_flight)

    async def _run(self, call: dict, generation: int, is_current: Callable[[], bool]) -> None:
        try:
            if generation != self._current_generation() or not is_current():
                logger.warning(
                    f"{self._log_id} - dropped tool call '{call.get('name')}' authored by a superseded assistant"
                )
                return
            await self._dispatch(call, is_current)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(f"{self._log_id} - tool call '{call.get('name')}' failed off-loop")

    async def drain(self) -> None:
        pending = list(self._in_flight)
        if not pending:
            return
        logger.info(f"{self._log_id} - waiting for {len(pending)} in-flight tool call(s)")
        done, still_running = await asyncio.wait(pending, timeout=TOOL_DRAIN_WARNING_SECONDS)
        if still_running:
            logger.warning(
                f"{self._log_id} - {len(still_running)} tool call(s) still running after {TOOL_DRAIN_WARNING_SECONDS}s"
            )
            remaining_done, _ = await asyncio.wait(still_running)
            done.update(remaining_done)
        for task in done:
            if not task.cancelled() and (exc := task.exception()) is not None:
                logger.warning(f"{self._log_id} - in-flight tool call ended with {exc!r}")
