import time


class ConversationClock:
    """One definition of "how long has it been quiet" for every leg and every audio path."""

    def __init__(self) -> None:
        self._last_activity = time.monotonic()
        self._audible_until = float("-inf")

    def mark_activity(self) -> None:
        self._last_activity = time.monotonic()

    def hold_audible_until(self, deadline: float) -> None:
        self._audible_until = max(self._audible_until, deadline)

    def hold_audible_for(self, seconds: float) -> None:
        self.hold_audible_until(time.monotonic() + seconds)

    def release_audible(self) -> None:
        self._audible_until = time.monotonic()

    def idle_for(self, seconds: float) -> None:
        self._last_activity = time.monotonic() - seconds

    def elapsed_silence(self) -> float:
        return time.monotonic() - max(self._last_activity, self._audible_until)
