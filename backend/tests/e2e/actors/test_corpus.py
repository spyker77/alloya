import re
from pathlib import Path

from tests.e2e.actors.corpus import ACTORS_BY_ID, CALLER_ACTORS

MATRIX = Path(__file__).resolve().parents[2] / "BEHAVIOUR_MATRIX.md"
DIRECTORS_NOTE = re.compile(r"^- \[([a-z0-9-]+)\] ", re.M)
SCENARIO_ROW = re.compile(r"^\| ((?:CA|AS|TE)-\d+) \|", re.M)


def test_every_directors_note_has_a_corpus_entry():
    documented = set(DIRECTORS_NOTE.findall(MATRIX.read_text()))

    assert documented == set(ACTORS_BY_ID)


def test_every_actor_targets_a_scenario_that_exists_in_the_matrix():
    known = set(SCENARIO_ROW.findall(MATRIX.read_text()))

    unknown = {s for actor in CALLER_ACTORS for s in actor.scenarios if s not in known}

    assert not unknown


def test_every_actor_names_at_least_one_scenario():
    unattached = [actor.fixture_id for actor in CALLER_ACTORS if not actor.scenarios]

    assert not unattached


def test_recorded_clips_all_belong_to_the_corpus():
    recorded = {path.stem for path in (Path(__file__).resolve().parent).glob("*.mp3")}

    assert recorded <= set(ACTORS_BY_ID)
