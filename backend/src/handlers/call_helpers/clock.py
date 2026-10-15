import asyncio
import time


class ConversationClock:
    def __init__(self) -> None:
        self._last_activity = self.now()
        self._audible_until = float("-inf")
        self.playback_until = float("-inf")

    def now(self) -> float:
        return time.monotonic()

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def mark_activity(self) -> None:
        self._last_activity = self.now()

    def hold_audible_until(self, deadline: float, silence_tail: float) -> None:
        self.playback_until = max(self.playback_until, deadline)
        self._audible_until = max(self._audible_until, deadline + silence_tail)

    def release_audible(self) -> None:
        self._audible_until = self.now()
        self.playback_until = min(self.playback_until, self.now())

    def idle_for(self, seconds: float) -> None:
        self._last_activity = self.now() - seconds

    def elapsed_silence(self) -> float:
        return self.now() - max(self._last_activity, self._audible_until)
