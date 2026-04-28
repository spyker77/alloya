import logging
import time
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

EventHandler = Callable[[dict], Awaitable[None]]
EventObserver = Callable[[str, dict, float], Awaitable[None]]


class EventDispatcher:
    def __init__(self, name: str = "EventDispatcher"):
        self.name = name
        self._handlers: dict[str, EventHandler] = {}
        self._observers: list[EventObserver] = []

    def register(self, event_type: str, handler: EventHandler) -> None:
        self._handlers[event_type] = handler

    def add_observer(self, observer: EventObserver) -> None:
        self._observers.append(observer)

    async def dispatch(self, event_type: str, data: dict) -> bool:
        mono_now = time.monotonic()
        for observer in self._observers:
            await observer(event_type, data, mono_now)
        handler = self._handlers.get(event_type)
        if handler:
            await handler(data)
            return True
        return False


class OpenAIEventDispatcher(EventDispatcher):
    def __init__(self):
        super().__init__(name="OpenAIDispatcher")

    async def dispatch_openai_event(self, response: dict) -> bool:
        event_type = response.get("type")
        if not event_type:
            return False
        return await self.dispatch(event_type, response)
