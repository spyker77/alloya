import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


# How long teardown waits for in-flight tool calls. They are already bounded by their own client timeouts;
# this is the backstop so a wedged one cannot hold the call record open.
TOOL_DRAIN_SECONDS = 25.0


class ToolCallRunner:
    """Runs tool calls off the provider receive loop. Deferral is what lets a call outlive the tool set that
    authored it, so the generation captured at spawn gates execution: a handoff supersedes it and it is dropped."""

    def __init__(
        self,
        dispatch: Callable[[dict], Awaitable[None]],
        log_id: str,
        current_generation: Callable[[], int],
    ) -> None:
        self._dispatch = dispatch
        self._log_id = log_id
        self._current_generation = current_generation
        self._in_flight: set[asyncio.Task] = set()

    async def spawn(self, call: dict, generation: int) -> None:
        task = asyncio.create_task(self._run(call, generation))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    @property
    def has_in_flight(self) -> bool:
        return any(not task.done() for task in self._in_flight)

    async def _run(self, call: dict, generation: int) -> None:
        try:
            if generation != self._current_generation():
                logger.warning(
                    f"{self._log_id} - dropped tool call '{call.get('name')}' authored by a superseded assistant"
                )
                return
            await self._dispatch(call)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(f"{self._log_id} - tool call '{call.get('name')}' failed off-loop")

    async def drain(self, timeout: float = TOOL_DRAIN_SECONDS) -> None:
        pending = list(self._in_flight)
        if not pending:
            return
        logger.info(f"{self._log_id} - waiting for {len(pending)} in-flight tool call(s)")
        done, still_running = await asyncio.wait(pending, timeout=timeout)
        if still_running:
            logger.warning(f"{self._log_id} - {len(still_running)} tool call(s) still running after {timeout}s")
        for task in done:
            if (exc := task.exception()) is not None:
                logger.warning(f"{self._log_id} - in-flight tool call ended with {exc!r}")
