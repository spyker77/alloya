from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf

from src.services.document_extraction import ExtractionResult, extract_llamaparse, extract_mistral_ocr, extract_pymupdf


def _make_ocr_page(markdown="", header=None, footer=None, tables=None):
    page = MagicMock()
    page.markdown = markdown
    page.header = header
    page.footer = footer
    page.tables = tables or []
    return page


async def test_extract_pymupdf_returns_text():
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 50), "Hello World", fontsize=12, fontname="helv")
    pdf_bytes = doc.tobytes()

    result = await extract_pymupdf(pdf_bytes)

    assert isinstance(result, ExtractionResult)
    assert "Hello" in result.text
    assert "World" in result.text
    assert result.cost_usd == 0.0


async def test_extract_pymupdf_multi_page():
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 50), f"Page {i + 1}", fontsize=12, fontname="helv")
    pdf_bytes = doc.tobytes()

    result = await extract_pymupdf(pdf_bytes)

    assert "Page 1" in result.text
    assert "Page 2" in result.text
    assert "Page 3" in result.text


async def test_extract_mistral_ocr_parses_response():
    table_obj = MagicMock()
    table_obj.markdown = "| Col A | Col B |\n|---|---|\n| 1 | 2 |"

    mock_ocr_response = MagicMock()
    mock_ocr_response.pages = [
        _make_ocr_page(markdown="# Title\n\nSome content here.", header="Document Header", footer="Page 1 of 2"),
        _make_ocr_page(markdown="More content on page two.", header=None, footer="Page 2 of 2", tables=[table_obj]),
    ]

    mock_mistral = MagicMock()
    mock_mistral.ocr.process.return_value = mock_ocr_response

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.Mistral", return_value=mock_mistral),
    ):
        mock_config.MISTRAL_API_KEY = "test-key"
        result = await extract_mistral_ocr(b"fake-pdf-data", content_type="application/pdf")

    assert "Document Header" in result.text
    assert "# Title" in result.text
    assert "Some content here" in result.text
    assert "Page 1 of 2" in result.text
    assert "More content on page two" in result.text
    assert "Col A" in result.text
    assert "Page 2 of 2" in result.text
    assert result.pages == 2
    assert result.provider == "mistral-ocr-latest"
    assert result.cost_usd == 2 * 0.002


async def test_extract_mistral_ocr_skips_duplicate_tables():
    table_md = "| A | B |\n|---|---|\n| 1 | 2 |"

    table_obj = MagicMock()
    table_obj.markdown = table_md

    mock_ocr_response = MagicMock()
    mock_ocr_response.pages = [_make_ocr_page(markdown=f"Some text\n\n{table_md}", tables=[table_obj])]

    mock_mistral = MagicMock()
    mock_mistral.ocr.process.return_value = mock_ocr_response

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.Mistral", return_value=mock_mistral),
    ):
        mock_config.MISTRAL_API_KEY = "test-key"
        result = await extract_mistral_ocr(b"fake-pdf-data", content_type="application/pdf")

    # Table should appear exactly once.
    assert result.text.count("| A | B |") == 1
    assert result.pages == 1


async def test_extract_mistral_ocr_uses_content_type_in_data_uri():
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    mock_ocr_response = MagicMock()
    mock_ocr_response.pages = [_make_ocr_page(markdown="DOCX content here.")]

    mock_mistral = MagicMock()
    mock_mistral.ocr.process.return_value = mock_ocr_response

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.Mistral", return_value=mock_mistral),
    ):
        mock_config.MISTRAL_API_KEY = "test-key"
        result = await extract_mistral_ocr(b"fake-docx-data", content_type=docx_mime)

    assert "DOCX content here" in result.text
    assert result.pages == 1

    # Verify the data URI contains the DOCX MIME type, not application/pdf.
    call_kwargs = mock_mistral.ocr.process.call_args.kwargs
    document_url = call_kwargs["document"]["document_url"]
    assert document_url.startswith(f"data:{docx_mime};base64,")


async def test_extract_mistral_ocr_embeds_pdf_content_type_in_data_uri():
    mock_ocr_response = MagicMock()
    mock_ocr_response.pages = [_make_ocr_page(markdown="PDF content.")]

    mock_mistral = MagicMock()
    mock_mistral.ocr.process.return_value = mock_ocr_response

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.Mistral", return_value=mock_mistral),
    ):
        mock_config.MISTRAL_API_KEY = "test-key"
        await extract_mistral_ocr(b"fake-pdf-data", "application/pdf")

    call_kwargs = mock_mistral.ocr.process.call_args.kwargs
    document_url = call_kwargs["document"]["document_url"]
    assert document_url.startswith("data:application/pdf;base64,")


async def test_extract_llamaparse_markdown_pages():
    mock_page1 = MagicMock()
    mock_page1.markdown = "# Page 1 content"
    mock_page2 = MagicMock()
    mock_page2.markdown = "# Page 2 content"

    mock_result = MagicMock()
    mock_result.markdown = MagicMock()
    mock_result.markdown.pages = [mock_page1, mock_page2]
    mock_result.text = None

    mock_client = MagicMock()
    mock_client.parsing.parse = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.AsyncLlamaCloud", return_value=mock_client),
    ):
        mock_config.LLAMAPARSE_API_KEY = "test-key"
        result = await extract_llamaparse(b"fake-pdf-data", "test.pdf")

    assert "Page 1 content" in result.text
    assert "Page 2 content" in result.text
    assert result.pages == 2
    assert result.provider == "llamaparse"


async def test_extract_llamaparse_falls_back_to_text():
    mock_text_page = MagicMock()
    mock_text_page.text = "Fallback plain text"

    mock_result = MagicMock()
    mock_result.markdown = MagicMock()
    mock_result.markdown.pages = []  # no markdown pages
    mock_result.text = MagicMock()
    mock_result.text.pages = [mock_text_page]

    mock_client = MagicMock()
    mock_client.parsing.parse = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.document_extraction.CONFIG") as mock_config,
        patch("src.services.document_extraction.AsyncLlamaCloud", return_value=mock_client),
    ):
        mock_config.LLAMAPARSE_API_KEY = "test-key"
        result = await extract_llamaparse(b"fake-pdf-data", "test.pdf")

    assert "Fallback plain text" in result.text
    assert result.pages == 1
