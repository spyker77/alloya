import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

TaskFunction = Callable[..., Awaitable[dict[str, Any]]]


def report_failures(task: TaskFunction) -> TaskFunction:
    @functools.wraps(task)
    async def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await task(*args, **kwargs)
        except Exception as e:
            logging.getLogger(task.__module__).exception(f"Error in {task.__name__}")
            return {"status": "error", "message": str(e)}

    return run
