from tests.manual import _provider_facts


def test_an_answer_with_a_pipe_or_a_line_break_survives_the_next_flush(tmp_path, monkeypatch):
    path = tmp_path / "PROVIDER_FACTS.md"
    monkeypatch.setattr(_provider_facts, "FACTS_FILE", path)
    monkeypatch.setattr(_provider_facts, "recorded", [])

    _provider_facts.record_fact("first", "Q?", "a | b («<tool_result>\n{}</tool_result>»)")
    _provider_facts.flush_facts()
    _provider_facts.record_fact("second", "Q?", "fine")
    _provider_facts.flush_facts()

    rows = [line.split(" | ")[:3] for line in path.read_text().splitlines() if line.startswith("| `")]
    assert rows == [["| `first`", "Q?", "a / b («<tool_result> {}</tool_result>»)"], ["| `second`", "Q?", "fine"]]
