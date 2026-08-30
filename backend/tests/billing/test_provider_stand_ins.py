from ._spec import report, wire_protocol_methods, wire_provider_stand_ins


def test_a_test_double_for_a_wire_provider_must_answer_the_capability_question():
    assert report(wire_provider_stand_ins()) == ""


def test_the_capability_method_is_part_of_the_protocol_the_guard_reads():
    assert "polls_channel" in wire_protocol_methods()
