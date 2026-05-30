import pytest

from src.services.knowledge import SUPPORTED_MIMES
from src.utils.uploads import _resolve_content_type, sanitize_filename


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\system32\\evil.txt", "evil.txt"),
        ("  ../secret .pdf  ", "secret .pdf"),
        ("отчёт о звонках.docx", "отчёт о звонках.docx"),
        ("", "document"),
        ("///", "document"),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize(
    "browser_mime,filename,expected",
    [
        ("application/pdf", "report.pdf", "application/pdf"),
        ("text/plain", "notes.txt", "text/plain"),
        ("text/markdown", "readme.md", "text/markdown"),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        # Browser sends a generic MIME — fall back to the extension.
        ("application/octet-stream", "report.pdf", "application/pdf"),
        (
            "application/octet-stream",
            "doc.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("application/octet-stream", "notes.txt", "text/plain"),
        # No extension or unsupported.
        ("application/octet-stream", "file", None),
        ("application/octet-stream", None, None),
        ("video/mp4", "movie.mp4", None),
    ],
    ids=[
        "pdf_mime",
        "txt_mime",
        "md_mime",
        "docx_mime",
        "fallback_pdf_ext",
        "fallback_docx_ext",
        "fallback_txt_ext",
        "no_extension",
        "no_filename",
        "unsupported_type",
    ],
)
def test_resolve_content_type(browser_mime, filename, expected):
    assert _resolve_content_type(browser_mime, filename, SUPPORTED_MIMES) == expected
