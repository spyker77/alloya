import time


class AudioClock:
    """Maps the provider's buffer-milliseconds onto our monotonic clock."""

    def __init__(self) -> None:
        self._window_start: float | None = None

    def on_append(self, mono_now: float) -> None:
        if self._window_start is None:
            self._window_start = mono_now

    def on_commit(self) -> None:
        self._window_start = None

    def at(self, buffer_ms: float) -> float | None:
        if self._window_start is None or buffer_ms < 0:
            return None
        return self._window_start + buffer_ms / 1000.0

    def elapsed_since(self, buffer_ms: float) -> float | None:
        at = self.at(buffer_ms)
        return None if at is None else (time.monotonic() - at) * 1000.0
