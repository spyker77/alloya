"""Benchmark: PDF extraction strategies for RAG knowledge base.

Compares extraction strategies on the same set of PDF files and
evaluates them across multiple dimensions:
  - Extraction quality (text completeness, table fidelity, image handling)
  - Chunking quality (how well chunks preserve semantic coherence)
  - Retrieval quality (end-to-end RAG search accuracy)
  - Performance (speed, cost)

Extraction strategies:
  1. pymupdf      — current production approach: page.get_text()
  2. docling      — IBM Docling with CPU-only heuristic pipeline
  3. vision       — OpenAI GPT-4o Vision: render pages as images, extract via VLM
  4. hybrid       — PyMuPDF for text-heavy pages, GPT-4o Vision for pages with images
  5. mistral_ocr  — Mistral OCR API: purpose-built document OCR, returns Markdown
  6. llamaparse   — LlamaParse API: agentic document parser optimized for RAG

Run:
    cd backend && uv run python -m tests.manual.bench_extraction [--pdf-dir DIR] [--quick]

Requires:
    pip install docling       (for Docling strategy)
    pip install mistralai     (for Mistral OCR strategy)
    pip install llama-cloud   (for LlamaParse strategy)
    OPENAI_API_KEY env var    (for Vision + hybrid strategies)
    MISTRAL_API_KEY env var   (for Mistral OCR strategy)
    LLAMAPARSE_API_KEY env var (for LlamaParse strategy)
"""

import argparse
import asyncio
import base64
import json
import logging
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf
from langchain_text_splitters import RecursiveCharacterTextSplitter

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants (matching production values in knowledge.py)
# ---------------------------------------------------------------------------

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
VISION_MODEL = "gpt-4o"
VISION_DPI = 150  # resolution for page rendering (150 balances quality vs payload size)
VISION_MAX_PAGES_PER_REQUEST = 1  # pages per API call (1 avoids payload/timeout issues)
VISION_DETAIL = "high"  # "low" = 65 tokens fixed; "high" = tiled, more accurate
VISION_TIMEOUT = 120  # seconds per API call


# ---------------------------------------------------------------------------
# Result data classes
# ---------------------------------------------------------------------------


@dataclass
class ExtractionResult:
    """Result from a single extraction strategy on a single file."""

    strategy: str
    filename: str
    text: str
    page_count: int
    extract_seconds: float
    chunk_count: int
    chunks: list[str]
    char_count: int
    word_count: int
    line_count: int
    has_tables: bool  # heuristic: contains markdown table syntax or tab-aligned columns
    image_descriptions: int  # count of image/figure descriptions found
    error: str | None = None
    estimated_cost_usd: float = 0.0


@dataclass
class BenchmarkReport:
    """Aggregated benchmark report across all files and strategies."""

    results: list[ExtractionResult] = field(default_factory=list)

    def add(self, result: ExtractionResult) -> None:
        self.results.append(result)

    def strategies(self) -> list[str]:
        return sorted({r.strategy for r in self.results})

    def filenames(self) -> list[str]:
        return sorted({r.filename for r in self.results})

    def get(self, strategy: str, filename: str) -> ExtractionResult | None:
        for r in self.results:
            if r.strategy == strategy and r.filename == filename:
                return r
        return None


# ---------------------------------------------------------------------------
# Chunker (shared across all strategies)
# ---------------------------------------------------------------------------


def chunk_text(text: str) -> list[str]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        length_function=len,
        separators=["\n\n", "\n", ". ", "! ", "? ", "; ", ", ", " ", ""],
    )
    return splitter.split_text(text)


# ---------------------------------------------------------------------------
# Heuristic detectors
# ---------------------------------------------------------------------------


def detect_tables(text: str) -> bool:
    """Heuristic: check if extracted text contains table-like structures."""
    lines = text.split("\n")
    # Markdown tables: lines with |
    pipe_lines = sum(1 for line in lines if line.count("|") >= 2)
    if pipe_lines >= 3:
        return True
    # Tab-separated columns
    tab_lines = sum(1 for line in lines if line.count("\t") >= 2)
    return tab_lines >= 3


def count_image_descriptions(text: str) -> int:
    """Count references to images/figures/charts in extracted text."""
    markers = [
        "[image",
        "[figure",
        "[chart",
        "[diagram",
        "[photo",
        "[illustration",
        "image description:",
        "figure description:",
        "the image shows",
        "this figure",
        "the chart",
        "the diagram",
    ]
    count = 0
    text_lower = text.lower()
    for marker in markers:
        count += text_lower.count(marker)
    return count


# ---------------------------------------------------------------------------
# Strategy 1: PyMuPDF (current production)
# ---------------------------------------------------------------------------


def extract_pymupdf(file_data: bytes) -> tuple[str, int]:
    """Extract text using PyMuPDF page.get_text() — the current production approach."""
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    pages = [page.get_text() for page in doc]
    return "\n\n".join(pages), len(doc)


# ---------------------------------------------------------------------------
# Strategy 2: Docling (CPU-only)
# ---------------------------------------------------------------------------


def extract_docling(file_data: bytes, filename: str) -> tuple[str, int]:
    """Extract text using IBM Docling with default CPU pipeline."""
    try:
        from docling.document_converter import DocumentConverter
    except ImportError as e:
        raise ImportError("Docling not installed. Install with: pip install docling\nOr: uv pip install docling") from e

    import tempfile

    # Docling requires a file path, not bytes
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(file_data)
        tmp_path = tmp.name

    try:
        converter = DocumentConverter()
        result = converter.convert(tmp_path)
        text = result.document.export_to_markdown()
        page_count = len(result.document.pages) if hasattr(result.document, "pages") else 0
        # Fallback: count pages from PyMuPDF if Docling doesn't expose page count
        if page_count == 0:
            doc = pymupdf.open(stream=file_data, filetype="pdf")
            page_count = len(doc)
        return text, page_count
    finally:
        Path(tmp_path).unlink()


# ---------------------------------------------------------------------------
# Strategy 3: OpenAI Vision (full VLM extraction)
# ---------------------------------------------------------------------------


async def _vision_call_with_retry(
    client: Any,
    content: list[dict[str, Any]],
    system_prompt: str,
    max_retries: int = 3,
) -> str:
    """Call OpenAI Vision API with retry logic for connection errors."""
    for attempt in range(max_retries):
        try:
            response = await client.chat.completions.create(
                model=VISION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content},
                ],
                temperature=0,
                max_completion_tokens=4096,
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            if attempt < max_retries - 1 and "connection" in str(e).lower():
                wait_time = 2 ** (attempt + 1)
                logger.warning(
                    f"    Connection error, retrying in {wait_time}s (attempt {attempt + 1}/{max_retries})..."
                )
                await asyncio.sleep(wait_time)
            else:
                raise
    return ""


async def extract_vision(file_data: bytes) -> tuple[str, int]:
    """Extract text by rendering each page as an image and sending to GPT-4o Vision."""
    import httpx
    from openai import AsyncOpenAI

    client = AsyncOpenAI(timeout=httpx.Timeout(VISION_TIMEOUT, connect=30))
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    page_count = len(doc)

    system_prompt = (
        "You are a document extraction assistant. Extract ALL content from this document page "
        "with high fidelity. Follow these rules:\n"
        "1. Preserve the document structure (headings, paragraphs, lists, tables)\n"
        "2. Format tables as Markdown tables with proper column alignment\n"
        "3. For images/charts/diagrams: describe what they show in [Image: description] format\n"
        "4. Preserve all numbers, dates, names, and specific details exactly\n"
        "5. Maintain the reading order of the document\n"
        "6. Use Markdown formatting for structure (# headings, - lists, **bold**, etc.)\n"
        "7. Do NOT add commentary or interpretation — extract only what's on the page"
    )

    pages_text: list[str] = []

    # Process pages one at a time to avoid payload/timeout issues
    for page_idx in range(page_count):
        page = doc[page_idx]
        pixmap = page.get_pixmap(dpi=VISION_DPI)
        image_bytes = pixmap.tobytes("png")
        b64 = base64.b64encode(image_bytes).decode()

        content: list[dict[str, Any]] = [
            {"type": "text", "text": f"Extract all content from page {page_idx + 1} of {page_count}."},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{b64}", "detail": VISION_DETAIL},
            },
        ]

        logger.info(f"    Vision: processing page {page_idx + 1}/{page_count}...")
        page_text = await _vision_call_with_retry(client, content, system_prompt)
        pages_text.append(page_text)

    return "\n\n".join(pages_text), page_count


# ---------------------------------------------------------------------------
# Strategy 4: Hybrid (PyMuPDF + Vision for image-heavy pages)
# ---------------------------------------------------------------------------


async def extract_hybrid(file_data: bytes) -> tuple[str, int]:
    """Hybrid: PyMuPDF for text pages, GPT-4o Vision for pages with images or no text."""
    import httpx
    from openai import AsyncOpenAI

    client = AsyncOpenAI(timeout=httpx.Timeout(VISION_TIMEOUT, connect=30))
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    page_count = len(doc)

    system_prompt = (
        "You are a document extraction assistant. Extract ALL content from this document page "
        "with high fidelity. Follow these rules:\n"
        "1. Preserve the document structure (headings, paragraphs, lists, tables)\n"
        "2. Format tables as Markdown tables with proper column alignment\n"
        "3. For images/charts/diagrams: describe what they show in [Image: description] format\n"
        "4. Preserve all numbers, dates, names, and specific details exactly\n"
        "5. Maintain the reading order of the document\n"
        "6. Use Markdown formatting for structure (# headings, - lists, **bold**, etc.)\n"
        "7. Do NOT add commentary or interpretation — extract only what's on the page"
    )

    page_results: list[tuple[int, str]] = []
    vision_pages: list[tuple[int, Any]] = []  # (page_index, page_object)

    # Phase 1: classify pages
    for i, page in enumerate(doc):
        text = page.get_text().strip()
        images = page.get_images()

        if not text or len(images) > 0:
            # Needs Vision: no extractable text or contains images
            vision_pages.append((i, page))
        else:
            page_results.append((i, text))

    logger.info(f"    Hybrid: {len(vision_pages)}/{page_count} pages need Vision")

    # Phase 2: process vision pages one at a time
    for page_idx, page in vision_pages:
        pixmap = page.get_pixmap(dpi=VISION_DPI)
        image_bytes = pixmap.tobytes("png")
        b64 = base64.b64encode(image_bytes).decode()

        content: list[dict[str, Any]] = [
            {"type": "text", "text": f"Extract all content from page {page_idx + 1} of {page_count}."},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{b64}", "detail": VISION_DETAIL},
            },
        ]

        logger.info(f"    Hybrid Vision: processing page {page_idx + 1}/{page_count}...")
        page_text = await _vision_call_with_retry(client, content, system_prompt)
        page_results.append((page_idx, page_text))

    # Sort by page order and join
    page_results.sort(key=lambda x: x[0])
    return "\n\n".join(text for _, text in page_results), page_count


# ---------------------------------------------------------------------------
# Strategy 5: Mistral OCR
# ---------------------------------------------------------------------------


def extract_mistral_ocr(file_data: bytes) -> tuple[str, int]:
    """Extract text using Mistral OCR API via raw HTTP.

    Uses raw HTTP instead of the SDK to access additional parameters not yet
    exposed in the Python SDK (v2.x): table_format, extract_header, extract_footer.
    These return richer structured data (separate tables, headers, footers, hyperlinks).
    """
    import httpx

    api_key = os.environ.get("MISTRAL_API_KEY")
    if not api_key:
        raise RuntimeError("MISTRAL_API_KEY environment variable not set")

    b64_pdf = base64.b64encode(file_data).decode("utf-8")

    response = httpx.post(
        "https://api.mistral.ai/v1/ocr",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": "mistral-ocr-latest",
            "document": {
                "type": "document_url",
                "document_url": f"data:application/pdf;base64,{b64_pdf}",
            },
            "include_image_base64": False,
            "table_format": "markdown",
            "extract_header": True,
            "extract_footer": True,
        },
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()

    pages_text = []
    for page in data.get("pages", []):
        parts = []

        # Include header if extracted
        header = page.get("header")
        if header:
            parts.append(header)

        # Main markdown content
        markdown = page.get("markdown", "")
        if markdown:
            parts.append(markdown)

        # Append any separately-extracted tables (not already in markdown)
        tables = page.get("tables", [])
        for table in tables:
            table_md = table.get("markdown", "")
            if table_md and table_md not in markdown:
                parts.append(table_md)

        # Include footer if extracted
        footer = page.get("footer")
        if footer:
            parts.append(footer)

        pages_text.append("\n\n".join(parts))

    page_count = len(data.get("pages", []))
    if page_count == 0:
        doc = pymupdf.open(stream=file_data, filetype="pdf")
        page_count = len(doc)

    return "\n\n".join(pages_text), page_count


# ---------------------------------------------------------------------------
# Strategy 6: LlamaParse
# ---------------------------------------------------------------------------


async def _llamaparse_extract(file_data: bytes, filename: str, tier: str) -> tuple[str, int]:
    """Extract text using LlamaParse API at the specified tier.

    Available tiers: cost_effective (3 cr/pg), agentic (10 cr/pg), agentic_plus (45 cr/pg).
    """
    from llama_cloud import AsyncLlamaCloud

    api_key = os.environ.get("LLAMAPARSE_API_KEY")
    if not api_key:
        raise RuntimeError("LLAMAPARSE_API_KEY environment variable not set")

    client = AsyncLlamaCloud(api_key=api_key)

    result = await client.parsing.parse(
        upload_file=(filename, file_data, "application/pdf"),
        tier=tier,
        version="latest",
        output_options={
            "markdown": {
                "annotate_links": True,
                "tables": {
                    "output_tables_as_markdown": True,
                    "compact_markdown_tables": True,
                    "merge_continued_tables": True,
                },
            },
        },
        processing_options={
            "aggressive_table_extraction": True,
            "ocr_parameters": {"languages": ["en", "ru"]},
            "ignore": {"ignore_diagonal_text": True},
        },
        expand=["text", "markdown"],
    )

    pages_text: list[str] = []
    if result.markdown and result.markdown.pages:
        pages_text.extend(page.markdown for page in result.markdown.pages)

    if not pages_text and result.text and result.text.pages:
        pages_text.extend(page.text for page in result.text.pages)

    page_count = len(pages_text)
    if page_count == 0:
        doc = pymupdf.open(stream=file_data, filetype="pdf")
        page_count = len(doc)

    return "\n\n".join(pages_text), page_count


async def extract_llamaparse_fast(file_data: bytes, filename: str) -> tuple[str, int]:
    """LlamaParse fast tier — 1 credit/page, no AI."""
    return await _llamaparse_extract(file_data, filename, "fast")


async def extract_llamaparse_cost_effective(file_data: bytes, filename: str) -> tuple[str, int]:
    """LlamaParse cost_effective tier — 3 credits/page."""
    return await _llamaparse_extract(file_data, filename, "cost_effective")


async def extract_llamaparse_agentic(file_data: bytes, filename: str) -> tuple[str, int]:
    """LlamaParse agentic tier — 10 credits/page."""
    return await _llamaparse_extract(file_data, filename, "agentic")


# ---------------------------------------------------------------------------
# Cost estimators
# ---------------------------------------------------------------------------


def estimate_vision_cost(file_data: bytes) -> float:
    """Estimate GPT-4o Vision API cost for a PDF file.

    Pricing (as of 2025):
      - Input image tokens: depends on resolution and detail level
      - High detail ~765 tokens per 512x512 tile + 85 base tokens
      - At 200 DPI, a letter-size page ~ 1700x2200 pixels ~ ~1100 tokens
      - Input price: $2.50/1M tokens, Output: $10.00/1M tokens
    """
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    page_count = len(doc)

    # Rough estimate: ~1100 input tokens per page, ~500 output tokens per page
    input_tokens = page_count * 1100
    output_tokens = page_count * 500
    cost = (input_tokens / 1_000_000 * 2.50) + (output_tokens / 1_000_000 * 10.00)
    return cost


def estimate_hybrid_cost(file_data: bytes) -> float:
    """Estimate cost for hybrid strategy (only Vision pages incur cost)."""
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    vision_pages = 0
    for page in doc:
        text = page.get_text().strip()
        images = page.get_images()
        if not text or len(images) > 0:
            vision_pages += 1

    input_tokens = vision_pages * 1100
    output_tokens = vision_pages * 500
    cost = (input_tokens / 1_000_000 * 2.50) + (output_tokens / 1_000_000 * 10.00)
    return cost


def estimate_mistral_ocr_cost(file_data: bytes) -> float:
    """Estimate Mistral OCR API cost for a PDF file.

    Pricing: $2 per 1,000 pages (standard), $1 per 1,000 pages (batch).
    Using standard pricing here.
    """
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    return len(doc) * 0.002


LLAMAPARSE_CREDITS_PER_PAGE = {"fast": 1, "cost_effective": 3, "agentic": 10, "agentic_plus": 45}
LLAMAPARSE_DOLLAR_PER_CREDIT = 1.25 / 1000  # $0.00125


def estimate_llamaparse_cost(file_data: bytes, tier: str = "agentic_plus") -> float:
    """Estimate LlamaParse API cost for a PDF file based on tier."""
    doc = pymupdf.open(stream=file_data, filetype="pdf")
    credits_per_page = LLAMAPARSE_CREDITS_PER_PAGE.get(tier, 45)
    return len(doc) * credits_per_page * LLAMAPARSE_DOLLAR_PER_CREDIT


# ---------------------------------------------------------------------------
# Run extraction for a single file + strategy
# ---------------------------------------------------------------------------


async def run_extraction(
    strategy: str,
    file_data: bytes,
    filename: str,
) -> ExtractionResult:
    """Run a single extraction strategy on a single file."""

    start = time.perf_counter()
    error = None
    text = ""
    page_count = 0
    cost = 0.0

    try:
        match strategy:
            case "pymupdf":
                text, page_count = extract_pymupdf(file_data)
            case "docling":
                text, page_count = await asyncio.to_thread(extract_docling, file_data, filename)
            case "vision":
                text, page_count = await extract_vision(file_data)
                cost = estimate_vision_cost(file_data)
            case "hybrid":
                text, page_count = await extract_hybrid(file_data)
                cost = estimate_hybrid_cost(file_data)
            case "mistral_ocr":
                text, page_count = await asyncio.to_thread(extract_mistral_ocr, file_data)
                cost = estimate_mistral_ocr_cost(file_data)
            case "llama_fast":
                text, page_count = await extract_llamaparse_fast(file_data, filename)
                cost = estimate_llamaparse_cost(file_data, "fast")
            case "llama_cost_effective":
                text, page_count = await extract_llamaparse_cost_effective(file_data, filename)
                cost = estimate_llamaparse_cost(file_data, "cost_effective")
            case "llama_agentic":
                text, page_count = await extract_llamaparse_agentic(file_data, filename)
                cost = estimate_llamaparse_cost(file_data, "agentic")
            case _:
                raise ValueError(f"Unknown strategy: {strategy}")
    except Exception as e:
        error = str(e)
        logger.error(f"  [{strategy}] {filename}: {e}")

    elapsed = time.perf_counter() - start
    chunks = chunk_text(text) if text else []

    return ExtractionResult(
        strategy=strategy,
        filename=filename,
        text=text,
        page_count=page_count,
        extract_seconds=elapsed,
        chunk_count=len(chunks),
        chunks=chunks,
        char_count=len(text),
        word_count=len(text.split()),
        line_count=text.count("\n") + 1 if text else 0,
        has_tables=detect_tables(text),
        image_descriptions=count_image_descriptions(text),
        error=error,
        estimated_cost_usd=cost,
    )


# ---------------------------------------------------------------------------
# Quality comparison: chunk overlap analysis
# ---------------------------------------------------------------------------


def compute_chunk_quality_metrics(chunks: list[str]) -> dict[str, float]:
    """Compute quality metrics for a set of chunks."""
    if not chunks:
        return {
            "avg_chunk_len": 0,
            "median_chunk_len": 0,
            "min_chunk_len": 0,
            "max_chunk_len": 0,
            "avg_words_per_chunk": 0,
            "broken_sentence_pct": 0,
        }

    lengths = [len(c) for c in chunks]
    word_counts = [len(c.split()) for c in chunks]

    # Broken sentences: chunks that start with a lowercase letter (mid-sentence split)
    broken = sum(1 for c in chunks if c and c[0].islower())
    broken_pct = broken / len(chunks) * 100

    return {
        "avg_chunk_len": statistics.mean(lengths),
        "median_chunk_len": statistics.median(lengths),
        "min_chunk_len": min(lengths),
        "max_chunk_len": max(lengths),
        "avg_words_per_chunk": statistics.mean(word_counts),
        "broken_sentence_pct": broken_pct,
    }


# ---------------------------------------------------------------------------
# Text diff / overlap analysis between strategies
# ---------------------------------------------------------------------------


def compute_text_overlap(text_a: str, text_b: str) -> float:
    """Compute word-level Jaccard similarity between two texts."""
    if not text_a or not text_b:
        return 0.0
    words_a = set(text_a.lower().split())
    words_b = set(text_b.lower().split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


def find_unique_content(text_a: str, text_b: str, min_length: int = 30) -> list[str]:
    """Find sentences in text_a that have no close match in text_b."""
    import re

    sentences_a = re.split(r"[.!?]\s+", text_a)
    unique = []
    text_b_lower = text_b.lower()
    for sent in sentences_a:
        sent = sent.strip()
        if len(sent) >= min_length:
            # Check if key words appear in text_b
            words = sent.lower().split()
            key_words = [w for w in words if len(w) > 4][:5]  # up to 5 significant words
            if key_words and not all(w in text_b_lower for w in key_words):
                unique.append(sent)
    return unique[:10]  # cap at 10


# ---------------------------------------------------------------------------
# Report printer
# ---------------------------------------------------------------------------


def print_report(report: BenchmarkReport) -> None:
    """Print a formatted benchmark report."""
    strategies = report.strategies()
    filenames = report.filenames()

    print("\n" + "=" * 80)
    print("  EXTRACTION BENCHMARK REPORT")
    print("=" * 80)

    for filename in filenames:
        print(f"\n{'─' * 80}")
        print(f"  FILE: {filename}")
        print(f"{'─' * 80}")

        results_for_file = [report.get(s, filename) for s in strategies]
        results_for_file = [r for r in results_for_file if r is not None]

        if not results_for_file:
            print("  (no results)")
            continue

        # Header
        print(f"\n  {'Metric':<30}", end="")
        for r in results_for_file:
            print(f"  {r.strategy:>12}", end="")
        print()
        print(f"  {'─' * 30}", end="")
        for _ in results_for_file:
            print(f"  {'─' * 12}", end="")
        print()

        # Basic metrics
        metrics = [
            ("Pages", lambda r: str(r.page_count)),
            ("Characters", lambda r: f"{r.char_count:,}"),
            ("Words", lambda r: f"{r.word_count:,}"),
            ("Lines", lambda r: f"{r.line_count:,}"),
            ("Chunks", lambda r: str(r.chunk_count)),
            ("Tables detected", lambda r: "Yes" if r.has_tables else "No"),
            ("Image descriptions", lambda r: str(r.image_descriptions)),
            ("Extraction time", lambda r: f"{r.extract_seconds:.2f}s"),
            ("Est. API cost", lambda r: f"${r.estimated_cost_usd:.4f}" if r.estimated_cost_usd > 0 else "—"),
            ("Error", lambda r: r.error[:40] if r.error else "—"),
        ]

        for label, fn in metrics:
            print(f"  {label:<30}", end="")
            for r in results_for_file:
                print(f"  {fn(r):>12}", end="")
            print()

        # Chunk quality metrics
        print("\n  Chunk Quality:")
        for r in results_for_file:
            if r.chunks:
                cq = compute_chunk_quality_metrics(r.chunks)
                print(f"    [{r.strategy}]")
                print(
                    f"      Avg chunk length:   {cq['avg_chunk_len']:.0f} chars / {cq['avg_words_per_chunk']:.0f} words"
                )
                print(f"      Chunk length range:  {cq['min_chunk_len']:.0f} – {cq['max_chunk_len']:.0f}")
                print(f"      Broken sentences:    {cq['broken_sentence_pct']:.1f}%")

        # Text overlap matrix
        if len(results_for_file) > 1:
            print("\n  Word Overlap (Jaccard similarity):")
            for i, r_a in enumerate(results_for_file):
                for r_b in results_for_file[i + 1 :]:
                    overlap = compute_text_overlap(r_a.text, r_b.text)
                    print(f"    {r_a.strategy} ↔ {r_b.strategy}: {overlap:.1%}")

        # Unique content analysis (what each strategy captures that others miss)
        pymupdf_result = report.get("pymupdf", filename)
        if pymupdf_result:
            for r in results_for_file:
                if r.strategy != "pymupdf" and not r.error:
                    unique_in_new = find_unique_content(r.text, pymupdf_result.text)
                    if unique_in_new:
                        print(f"\n  Content in [{r.strategy}] but NOT in [pymupdf] ({len(unique_in_new)} fragments):")
                        for frag in unique_in_new[:5]:
                            print(f"    → {frag[:100]}{'...' if len(frag) > 100 else ''}")

    # Summary table
    print(f"\n{'=' * 80}")
    print("  SUMMARY ACROSS ALL FILES")
    print(f"{'=' * 80}")
    print()

    for strategy in strategies:
        strategy_results = [r for r in report.results if r.strategy == strategy and not r.error]
        if not strategy_results:
            print(f"  [{strategy}] — all extractions failed")
            continue

        total_chars = sum(r.char_count for r in strategy_results)
        total_words = sum(r.word_count for r in strategy_results)
        total_chunks = sum(r.chunk_count for r in strategy_results)
        total_time = sum(r.extract_seconds for r in strategy_results)
        total_cost = sum(r.estimated_cost_usd for r in strategy_results)
        tables_found = sum(1 for r in strategy_results if r.has_tables)
        images_found = sum(r.image_descriptions for r in strategy_results)

        print(f"  [{strategy}]")
        print(f"    Files processed:     {len(strategy_results)}")
        print(f"    Total characters:    {total_chars:,}")
        print(f"    Total words:         {total_words:,}")
        print(f"    Total chunks:        {total_chunks}")
        print(f"    Total time:          {total_time:.2f}s")
        print(f"    Tables detected in:  {tables_found}/{len(strategy_results)} files")
        print(f"    Image descriptions:  {images_found}")
        if total_cost > 0:
            print(f"    Estimated API cost:  ${total_cost:.4f}")
        print()


def save_report_json(report: BenchmarkReport, output_path: Path) -> None:
    """Save report data as JSON for further analysis."""
    data = [
        {
            "strategy": r.strategy,
            "filename": r.filename,
            "page_count": r.page_count,
            "char_count": r.char_count,
            "word_count": r.word_count,
            "line_count": r.line_count,
            "chunk_count": r.chunk_count,
            "has_tables": r.has_tables,
            "image_descriptions": r.image_descriptions,
            "extract_seconds": r.extract_seconds,
            "estimated_cost_usd": r.estimated_cost_usd,
            "error": r.error,
            "chunk_quality": compute_chunk_quality_metrics(r.chunks),
            # First 3 chunks as sample (don't dump entire text)
            "sample_chunks": r.chunks[:3] if r.chunks else [],
        }
        for r in report.results
    ]

    output_path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    print(f"\nJSON report saved to: {output_path}")


# ---------------------------------------------------------------------------
# Sample PDF generator (for testing without external files)
# ---------------------------------------------------------------------------


def generate_sample_pdf() -> tuple[bytes, str]:
    """Generate a sample PDF with text, a table, and an image placeholder for testing."""
    doc = pymupdf.open()

    # Page 1: Text content
    page1 = doc.new_page(width=595, height=842)  # A4
    text = (
        "Restaurant «Золотой олень» — Restaurant Information\n\n"
        "About Us\n\n"
        "«Золотой олень» is a traditional Russian restaurant "
        "located in the heart of Moscow, Russia. Established in 1987 by Chef "
        "Konstantin Brenner, we have been serving authentic Russian cuisine for over "
        "35 years. The restaurant is family-owned and currently managed by his "
        "daughter, Anna Brenner, who took over as head chef in 2018.\n\n"
        "Our address is Tverskaya Street 15, 125009 Moscow, Russia."
    )
    page1.insert_text((50, 60), text, fontsize=11, fontname="helv")

    # Page 2: Table-like content
    page2 = doc.new_page(width=595, height=842)
    table_text = (
        "Menu — Main Courses\n\n"
        "Dish                              Price\n"
        "─────────────────────────────────────────\n"
        "Pork knuckle with sauerkraut      RUB 1490\n"
        "Veal schnitzel                    RUB 1690\n"
        "Cheese dumplings with onions      RUB 990\n"
        "Grilled pike-perch                RUB 1790\n"
        "Merchant-style beef with cabbage  RUB 1590\n\n"
        "Opening Hours\n\n"
        "Monday: Closed\n"
        "Tuesday–Thursday: 11:30–22:00\n"
        "Friday–Saturday: 11:30–23:00\n"
        "Sunday: 11:30–21:00"
    )
    page2.insert_text((50, 60), table_text, fontsize=11, fontname="helv")

    # Page 3: Image placeholder (a colored rectangle with text overlay)
    page3 = doc.new_page(width=595, height=842)
    # Draw a rectangle to simulate an image
    rect = pymupdf.Rect(50, 60, 545, 400)
    page3.draw_rect(rect, color=(0.8, 0.8, 0.8), fill=(0.95, 0.95, 0.95))
    page3.insert_text((200, 230), "[ Restaurant Interior Photo ]", fontsize=14, fontname="helv")
    page3.insert_text(
        (50, 440),
        (
            "Contact & Reservations\n\n"
            "Phone: +7 495 555 0142\n"
            "Email: reservations@zolotoy-olen.ru\n"
            "Website: www.zolotoy-olen-moscow.ru"
        ),
        fontsize=11,
        fontname="helv",
    )

    pdf_bytes = doc.tobytes()
    return pdf_bytes, "sample_restaurant.pdf"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark PDF extraction strategies")
    parser.add_argument("--pdf-dir", type=str, help="Directory containing PDF files to benchmark")
    parser.add_argument("--pdf", type=str, action="append", help="Specific PDF file(s) to benchmark")
    parser.add_argument("--quick", action="store_true", help="Only run pymupdf (no API cost)")
    parser.add_argument("--no-docling", action="store_true", help="Skip Docling strategy")
    parser.add_argument("--no-vision", action="store_true", help="Skip OpenAI Vision + hybrid strategies")
    parser.add_argument("--no-mistral", action="store_true", help="Skip Mistral OCR strategy")
    parser.add_argument("--no-llamaparse", action="store_true", help="Skip LlamaParse strategy")
    parser.add_argument(
        "--only",
        type=str,
        help="Run only these strategies (comma-separated, e.g. 'pymupdf,mistral_ocr,llamaparse')",
    )
    parser.add_argument("--output", type=str, help="Save JSON report to this path")
    parser.add_argument("--sample", action="store_true", help="Use a generated sample PDF (no files needed)")
    args = parser.parse_args()

    # Collect PDF files
    pdf_files: list[tuple[bytes, str]] = []

    if args.sample:
        data, name = generate_sample_pdf()
        pdf_files.append((data, name))
        print(f"Using generated sample PDF: {name}")

    if args.pdf:
        for pdf_path in args.pdf:
            p = Path(pdf_path)
            if p.exists() and p.suffix.lower() == ".pdf":
                pdf_files.append((p.read_bytes(), p.name))
            else:
                logger.warning(f"Skipping {pdf_path}: not found or not a PDF")

    if args.pdf_dir:
        pdf_dir = Path(args.pdf_dir)
        if pdf_dir.is_dir():
            pdf_files.extend((pdf_path.read_bytes(), pdf_path.name) for pdf_path in sorted(pdf_dir.glob("*.pdf")))
        else:
            logger.warning(f"Directory not found: {args.pdf_dir}")

    if not pdf_files:
        print("No PDF files specified. Use --pdf, --pdf-dir, or --sample.")
        print("\nUsage examples:")
        print("  python -m tests.manual.bench_extraction --sample")
        print("  python -m tests.manual.bench_extraction --sample --quick")
        print("  python -m tests.manual.bench_extraction --pdf my_document.pdf")
        print("  python -m tests.manual.bench_extraction --pdf-dir ./test_pdfs/")
        print("  python -m tests.manual.bench_extraction --pdf-dir ./test_pdfs/ --output results.json")
        sys.exit(1)

    # Determine strategies to run
    if args.only:
        strategies = [s.strip() for s in args.only.split(",")]
    elif args.quick:
        strategies = ["pymupdf"]
    else:
        strategies = ["pymupdf"]

        if not args.no_docling:
            try:
                import docling  # noqa: F401

                strategies.append("docling")
            except ImportError:
                logger.warning("Docling not installed — skipping. Install with: pip install docling")

        if not args.no_vision:
            if os.environ.get("OPENAI_API_KEY"):
                strategies.append("vision")
                strategies.append("hybrid")
            else:
                logger.warning("OPENAI_API_KEY not set — skipping Vision and Hybrid strategies")

        if not args.no_mistral:
            if os.environ.get("MISTRAL_API_KEY"):
                try:
                    import mistralai  # noqa: F401

                    strategies.append("mistral_ocr")
                except ImportError:
                    logger.warning("mistralai not installed — skipping. Install with: pip install mistralai")
            else:
                logger.warning("MISTRAL_API_KEY not set — skipping Mistral OCR strategy")

        if not args.no_llamaparse:
            if os.environ.get("LLAMAPARSE_API_KEY"):
                try:
                    import llama_cloud  # noqa: F401

                    strategies.append("llama_fast")
                    strategies.append("llama_cost_effective")
                    strategies.append("llama_agentic")
                except ImportError:
                    logger.warning("llama-cloud not installed — skipping. Install with: pip install llama-cloud")
            else:
                logger.warning("LLAMAPARSE_API_KEY not set — skipping LlamaParse strategy")

    print(f"\nStrategies: {', '.join(strategies)}")
    print(f"PDF files:  {len(pdf_files)}")
    print(f"{'─' * 60}")

    report = BenchmarkReport()

    for file_data, filename in pdf_files:
        doc = pymupdf.open(stream=file_data, filetype="pdf")
        page_count = len(doc)
        images_total = sum(len(page.get_images()) for page in doc)
        file_size_kb = len(file_data) / 1024

        print(f"\n  Processing: {filename} ({file_size_kb:.0f} KB, {page_count} pages, {images_total} embedded images)")

        for strategy in strategies:
            print(f"    Running [{strategy}]...", end=" ", flush=True)
            result = await run_extraction(strategy, file_data, filename)
            report.add(result)
            status = "OK" if not result.error else f"FAILED: {result.error[:60]}"
            print(
                f"{result.extract_seconds:.2f}s — {result.word_count:,} words, {result.chunk_count} chunks — {status}"
            )

    # Print report
    print_report(report)

    # Save JSON if requested
    if args.output:
        save_report_json(report, Path(args.output))


if __name__ == "__main__":
    asyncio.run(main())
