import asyncio
import time


class ConversationClock:
    """One definition of "how long has it been quiet" — and of time itself — for every leg and audio path.

    now()/wait() are the handler's single time authority: pacing bugs became testable only once tests could
    drive this seam instead of monkeypatching asyncio.sleep globally, which disabled every timeout at once.
    """

    def __init__(self) -> None:
        self._last_activity = self.now()
        self._audible_until = float("-inf")

    def now(self) -> float:
        return time.monotonic()

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def mark_activity(self) -> None:
        self._last_activity = self.now()

    def hold_audible_until(self, deadline: float) -> None:
        self._audible_until = max(self._audible_until, deadline)

    def hold_audible_for(self, seconds: float) -> None:
        self.hold_audible_until(self.now() + seconds)

    def release_audible(self) -> None:
        self._audible_until = self.now()

    def idle_for(self, seconds: float) -> None:
        self._last_activity = self.now() - seconds

    def elapsed_silence(self) -> float:
        return self.now() - max(self._last_activity, self._audible_until)
