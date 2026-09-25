import pytest
from scripts.pytest_workers import targets_one_file


@pytest.mark.parametrize(
    "args",
    [
        ["tests/handlers/call_helpers/test_control_plane_phantom_transcript.py"],
        [
            "tests/handlers/call_helpers/test_control_plane_parity.py::test_parity_a_read_back_left_unconfirmed_is_asked_about_once"
        ],
        [
            "tests/handlers/call_helpers/test_control_plane_parity.py::test_parity_a_read_back_left_unconfirmed_is_asked_about_once",
            "tests/handlers/call_helpers/test_control_plane_parity.py::test_parity_the_dead_air[telephony::web]",
        ],
        ["tests/manual/test_control_conformance.py::ScenarioTests::test_one"],
    ],
)
def test_one_file_or_node_ids_inside_it_run_in_process(args):
    assert targets_one_file(args)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["tests"],
        ["tests/handlers"],
        ["tests/handlers/call_helpers/test_control_plane_parity.py", "tests/handlers/test_call.py"],
        ["tests/handlers/call_helpers/test_control_plane_parity.py::test_a", "tests/handlers/test_call.py::test_b"],
    ],
)
def test_the_suite_a_directory_or_several_files_keep_the_workers(args):
    assert not targets_one_file(args)
