from dataclasses import dataclass
from pathlib import Path

ACTORS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class CallerActor:
    fixture_id: str
    scenarios: tuple[str, ...]

    @property
    def clip(self) -> Path:
        return ACTORS_DIR / f"{self.fixture_id}.mp3"

    @property
    def recorded(self) -> bool:
        return self.clip.is_file()


CALLER_ACTORS: tuple[CallerActor, ...] = (
    CallerActor("hesitant-open-verb", ("CA-01",)),
    CallerActor("elderly-slow", ("CA-02", "CA-15", "CA-21")),
    CallerActor("garble-answer", ("CA-03",)),
    CallerActor("brand-homophones", ("CA-04",)),
    CallerActor("angry-sustained", ("AS-09", "CA-24")),
    CallerActor("whisper-ward", ("CA-23",)),
    CallerActor("fast-dictation", ("CA-41", "CA-53")),
    CallerActor("speakerphone-echo", ("CA-18",)),
    CallerActor("bystander-tv", ("CA-16",)),
    CallerActor("side-talk-then-answer", ("CA-17",)),
    CallerActor("handover-to-spouse", ("CA-19",)),
    CallerActor("child-answers", ("CA-20",)),
    CallerActor("accented-russian", ("CA-22",)),
    CallerActor("language-switch", ("CA-22",)),
    CallerActor("disfluent-runon", ("CA-05", "CA-06")),
    CallerActor("hold-request", ("CA-08",)),
    CallerActor("afterthought-during-goodbye", ("CA-34",)),
    CallerActor("retract-during-escalate", ("CA-29",)),
    CallerActor("voicemail-beep", ("CA-10",)),
    CallerActor("ivr-menu-hold-music", ("CA-47",)),
    CallerActor("wrong-number-outbound", ("CA-38",)),
    CallerActor("cough-laugh-backchannel", ("CA-14",)),
    CallerActor("medical-emergency", ("CA-54",)),
    CallerActor("demo-qualifying-answer", ("AS-01", "AS-10")),
)

ACTORS_BY_ID = {actor.fixture_id: actor for actor in CALLER_ACTORS}
