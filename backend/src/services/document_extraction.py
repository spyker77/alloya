import asyncio
import base64
import logging
from dataclasses import dataclass

import pymupdf
from llama_cloud import AsyncLlamaCloud
from llama_cloud.types.parsing_create_params import (
    OutputOptions,
    OutputOptionsMarkdown,
    OutputOptionsMarkdownTables,
    ProcessingOptions,
    ProcessingOptionsIgnore,
    ProcessingOptionsOcrParameters,
)
from mistralai.client import Mistral

from src.config import CONFIG
from src.services.cost_tracking import LLAMAPARSE_COST_PER_PAGE, MISTRAL_OCR_COST_PER_PAGE

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExtractionResult:
    text: str
    pages: int = 0
    provider: str = ""
    cost_per_page: float = 0.0

    @property
    def cost_usd(self) -> float:
        return self.pages * self.cost_per_page


async def extract_pymupdf(file_data: bytes) -> ExtractionResult:
    # Free and instant but poor markdown: no table detection, broken reading order,
    # 52.8% broken sentences in chunked output.
    def _extract(data: bytes) -> str:
        doc = pymupdf.open(stream=data, filetype="pdf")
        return "\n\n".join(page.get_text() for page in doc)

    text = await asyncio.to_thread(_extract, file_data)
    return ExtractionResult(text=text)


async def extract_mistral_ocr(file_data: bytes, content_type: str) -> ExtractionResult:
    # Cost: $2 per 1,000 pages ($1 batch). Quality: 3.7% broken sentences.
    b64_content = base64.b64encode(file_data).decode("utf-8")

    is_docx = content_type != "application/pdf"

    def _call_ocr() -> list[str]:
        client = Mistral(api_key=CONFIG.MISTRAL_API_KEY)
        ocr_kwargs: dict = {
            "model": "mistral-ocr-latest",
            "document": {"type": "document_url", "document_url": f"data:{content_type};base64,{b64_content}"},
            "include_image_base64": False,
            "table_format": "markdown",
            "extract_header": True,
            "extract_footer": True,
        }
        # Mistral OCR requires image_limit=0 for non-PDF (extracted images only base64 for DOCX).
        if is_docx:
            ocr_kwargs["image_limit"] = 0

        ocr_response = client.ocr.process(**ocr_kwargs)

        pages_text = []
        for page in ocr_response.pages:
            parts = []

            if page.header:
                parts.append(page.header)

            if page.markdown:
                parts.append(page.markdown)

            if hasattr(page, "tables") and page.tables:
                for table in page.tables:
                    table_md = getattr(table, "markdown", "")
                    if table_md and table_md not in (page.markdown or ""):
                        parts.append(table_md)

            if page.footer:
                parts.append(page.footer)

            pages_text.append("\n\n".join(parts))

        return pages_text

    pages_text = await asyncio.to_thread(_call_ocr)
    return ExtractionResult(
        text="\n\n".join(pages_text),
        pages=len(pages_text),
        provider="mistral-ocr-latest",
        cost_per_page=MISTRAL_OCR_COST_PER_PAGE,
    )


async def extract_llamaparse(file_data: bytes, filename: str) -> ExtractionResult:
    # Cost: ~$0.004/page (3 credits x $1.25/1k). Quality: 1.6% broken sentences.
    client = AsyncLlamaCloud(api_key=CONFIG.LLAMAPARSE_API_KEY)

    result = await client.parsing.parse(
        upload_file=(filename, file_data, "application/pdf"),
        tier="cost_effective",
        version="latest",
        output_options=OutputOptions(
            markdown=OutputOptionsMarkdown(
                annotate_links=True,
                tables=OutputOptionsMarkdownTables(
                    output_tables_as_markdown=True,
                    compact_markdown_tables=True,
                    merge_continued_tables=True,
                ),
            ),
        ),
        processing_options=ProcessingOptions(
            aggressive_table_extraction=True,
            ocr_parameters=ProcessingOptionsOcrParameters(languages=["ru", "en"]),
            ignore=ProcessingOptionsIgnore(ignore_diagonal_text=True),
        ),
        expand=["text", "markdown"],
    )

    pages_text: list[str] = []
    if result.markdown and result.markdown.pages:
        pages_text.extend(page.markdown for page in result.markdown.pages)

    if not pages_text and result.text and result.text.pages:
        pages_text.extend(page.text for page in result.text.pages)

    return ExtractionResult(
        text="\n\n".join(pages_text),
        pages=len(pages_text),
        provider="llamaparse",
        cost_per_page=LLAMAPARSE_COST_PER_PAGE,
    )
