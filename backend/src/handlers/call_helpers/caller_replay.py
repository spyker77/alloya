from dataclasses import dataclass, field

PCM16_BYTES = 2


@dataclass(frozen=True)
class ReplaySegment:
    frames: tuple[bytes, ...]
    rate: int
    committed: bool


def frame_seconds(frame: bytes, rate: int) -> float:
    return len(frame) / (PCM16_BYTES * rate)


@dataclass
class CallerReplay:
    max_seconds: float
    _frames: list[tuple[bytes, int]] = field(default_factory=list)
    _commits: list[int] = field(default_factory=list)
    _seconds: float = 0.0

    def forwarded(self, frames: tuple[bytes, ...], rate: int) -> None:
        for frame in frames:
            self._frames.append((frame, rate))
            self._seconds += frame_seconds(frame, rate)
        dropped = 0
        while self._seconds > self.max_seconds and dropped < len(self._frames):
            self._seconds -= frame_seconds(*self._frames[dropped])
            dropped += 1
        self._drop(dropped)

    def committed(self) -> None:
        if self._frames and (not self._commits or self._commits[-1] != len(self._frames)):
            self._commits.append(len(self._frames))

    def settled(self) -> None:
        if self._commits:
            consumed = self._commits[-1]
            self._seconds -= sum(frame_seconds(frame, rate) for frame, rate in self._frames[:consumed])
            self._drop(consumed)

    def buffered_seconds(self) -> float:
        return self._seconds

    def segments(self) -> list[ReplaySegment]:
        pieces: list[ReplaySegment] = []
        cursor = 0
        for end in [*self._commits, len(self._frames)]:
            if end > cursor:
                chunk = self._frames[cursor:end]
                pieces.append(ReplaySegment(tuple(frame for frame, _ in chunk), chunk[-1][1], end in self._commits))
                cursor = end
        return pieces

    def _drop(self, count: int) -> None:
        if count:
            del self._frames[:count]
            self._commits = [mark - count for mark in self._commits if mark > count]
