from src.handlers.call import _extract_file_citations


def test_no_annotations_returns_empty_list():
    output = [{"content": [{"type": "output_audio", "transcript": "hi there"}]}]
    assert _extract_file_citations(output) == []


def test_extracts_file_citation_annotations():
    output = [
        {
            "content": [
                {
                    "type": "output_audio",
                    "transcript": "according to the manual",
                    "annotations": [
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                    ],
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [{"file_id": "f_1", "filename": "manual.pdf"}]


def test_deduplicates_by_file_id():
    output = [
        {
            "content": [
                {
                    "type": "output_audio",
                    "transcript": "..",
                    "annotations": [
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                        {"type": "file_citation", "file_id": "f_2", "filename": "policy.pdf"},
                    ],
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [
        {"file_id": "f_1", "filename": "manual.pdf"},
        {"file_id": "f_2", "filename": "policy.pdf"},
    ]


def test_ignores_non_file_citation_annotations():
    output = [
        {
            "content": [
                {
                    "annotations": [
                        {"type": "url_citation", "url": "https://example.com"},
                        {"type": "file_citation", "file_id": "f_1", "filename": "doc.pdf"},
                    ]
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [{"file_id": "f_1", "filename": "doc.pdf"}]


def test_missing_filename_uses_empty_string():
    output = [{"content": [{"annotations": [{"type": "file_citation", "file_id": "f_x"}]}]}]
    assert _extract_file_citations(output) == [{"file_id": "f_x", "filename": ""}]


def test_missing_file_id_is_dropped():
    output = [{"content": [{"annotations": [{"type": "file_citation", "filename": "ghost.pdf"}]}]}]
    assert _extract_file_citations(output) == []


def test_multiple_output_items_combined():
    output = [
        {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_1", "filename": "a.pdf"}]}]},
        {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_2", "filename": "b.pdf"}]}]},
    ]
    assert _extract_file_citations(output) == [
        {"file_id": "f_1", "filename": "a.pdf"},
        {"file_id": "f_2", "filename": "b.pdf"},
    ]
