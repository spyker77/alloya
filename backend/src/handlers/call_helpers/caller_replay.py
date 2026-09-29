from dataclasses import dataclass, field

PCM16_BYTES = 2


@dataclass(frozen=True)
class ReplaySegment:
    frames: tuple[bytes, ...]
    rate: int
    committed: bool


@dataclass(frozen=True)
class ReplaySettlement:
    consumed_speech_seconds: float | None
    available_speech_seconds: float | None
    ambiguous: bool


@dataclass(frozen=True)
class ReplayFrontier:
    frame: int
    speech_seconds: float


def frame_seconds(frame: bytes, rate: int) -> float:
    return len(frame) / (PCM16_BYTES * rate)


@dataclass
class CallerReplay:
    max_seconds: float
    _frames: list[tuple[bytes, int, bool]] = field(default_factory=list)
    _commits: list[ReplayFrontier] = field(default_factory=list)
    _requests: list[ReplayFrontier] = field(default_factory=list)
    _frame_offset: int = 0
    _seconds: float = 0.0
    _speech_seconds: float = 0.0
    _settled_speech_seconds: float = 0.0
    _uncertain: bool = False
    _replayed_uncertain: bool = False

    def forwarded(self, frames: tuple[bytes, ...], rate: int, speech_frames: int) -> None:
        for index, frame in enumerate(frames):
            speech = index >= len(frames) - speech_frames
            self._frames.append((frame, rate, speech))
            seconds = frame_seconds(frame, rate)
            self._seconds += seconds
            if speech:
                self._speech_seconds += seconds
        dropped = 0
        while self._seconds > self.max_seconds and dropped < len(self._frames):
            self._seconds -= frame_seconds(*self._frames[dropped][:2])
            dropped += 1
        self._drop_frames(dropped)

    def committed(self) -> None:
        end = self._frame_offset + len(self._frames)
        if self._frames and (not self._commits or self._commits[-1].frame != end):
            self._commits.append(ReplayFrontier(end, self._speech_seconds))

    def settled(self) -> ReplaySettlement:
        ambiguous, self._replayed_uncertain = self._replayed_uncertain, False
        speech_seconds = available_seconds = None
        if self._commits:
            consumed = self._requests[0] if self._requests else self._commits[0]
            speech_seconds = consumed.speech_seconds - self._settled_speech_seconds
            available_seconds = self._commits[-1].speech_seconds - self._settled_speech_seconds
            self._settled_speech_seconds = consumed.speech_seconds
            self._uncertain = self._commits[-1].speech_seconds > consumed.speech_seconds
            self._commits = [mark for mark in self._commits if mark.frame > consumed.frame]
            self._requests = [mark for mark in self._requests if mark.frame > consumed.frame]
            self._drop_frames(max(0, consumed.frame - self._frame_offset))
            self._seconds = sum(frame_seconds(frame, rate) for frame, rate, _ in self._frames)
        return ReplaySettlement(speech_seconds, available_seconds, ambiguous)

    def requested(self) -> None:
        if self._commits and (not self._requests or self._requests[-1] != self._commits[-1]):
            self._requests.append(self._commits[-1])

    def session_replaced(self) -> None:
        self._replayed_uncertain = self._uncertain
        self._requests.clear()
        committed = {mark.frame for mark in self._commits}
        self._commits.clear()
        self._speech_seconds = self._settled_speech_seconds = 0.0
        for index, (frame, rate, speech) in enumerate(self._frames, self._frame_offset + 1):
            if speech:
                self._speech_seconds += frame_seconds(frame, rate)
            if index in committed:
                self._commits.append(ReplayFrontier(index, self._speech_seconds))

    def buffered_seconds(self) -> float:
        return self._seconds

    def segments(self) -> list[ReplaySegment]:
        pieces: list[ReplaySegment] = []
        cursor = self._frame_offset
        committed = [mark.frame for mark in self._commits]
        for end in [*committed, self._frame_offset + len(self._frames)]:
            if end > cursor:
                chunk = self._frames[cursor - self._frame_offset : end - self._frame_offset]
                pieces.append(ReplaySegment(tuple(frame for frame, _, _ in chunk), chunk[-1][1], end in committed))
                cursor = end
        return pieces

    def _drop_frames(self, count: int) -> None:
        if count:
            del self._frames[:count]
            self._frame_offset += count
