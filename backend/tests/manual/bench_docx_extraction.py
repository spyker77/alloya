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

from langchain_text_splitters import RecursiveCharacterTextSplitter

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

logger = logging.getLogger(__name__)


CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@dataclass
class ExtractionResult:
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
    has_tables: bool
    image_descriptions: int
    error: str | None = None
    estimated_cost_usd: float = 0.0


@dataclass
class BenchmarkReport:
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


def chunk_text(text: str) -> list[str]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        length_function=len,
        separators=["\n\n", "\n", ". ", "! ", "? ", "; ", ", ", " ", ""],
    )
    return splitter.split_text(text)


def detect_tables(text: str) -> bool:
    lines = text.split("\n")
    pipe_lines = sum(1 for line in lines if line.count("|") >= 2)
    if pipe_lines >= 3:
        return True
    tab_lines = sum(1 for line in lines if line.count("\t") >= 2)
    return tab_lines >= 3


def count_image_descriptions(text: str) -> int:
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
        "img src=",
    ]
    count = 0
    text_lower = text.lower()
    for marker in markers:
        count += text_lower.count(marker)
    return count


def extract_mistral_ocr(file_data: bytes) -> tuple[str, int, int]:
    from mistralai.client import Mistral

    api_key = os.environ.get("MISTRAL_API_KEY")
    if not api_key:
        raise RuntimeError("MISTRAL_API_KEY environment variable not set")

    b64_doc = base64.b64encode(file_data).decode("utf-8")

    client = Mistral(api_key=api_key)
    ocr_response = client.ocr.process(
        model="mistral-ocr-latest",
        document={
            "type": "document_url",
            "document_url": f"data:{DOCX_MIME};base64,{b64_doc}",
        },
        include_image_base64=False,
        image_limit=0,
        table_format="markdown",
        extract_header=True,
        extract_footer=True,
    )

    pages_text = []
    for page in ocr_response.pages:
        parts = []

        if page.header:
            parts.append(page.header)

        if page.markdown:
            parts.append(page.markdown)

        # Append separately-extracted tables not already in the main markdown
        if hasattr(page, "tables") and page.tables:
            for table in page.tables:
                table_md = getattr(table, "markdown", "")
                if table_md and table_md not in (page.markdown or ""):
                    parts.append(table_md)

        if page.footer:
            parts.append(page.footer)

        pages_text.append("\n\n".join(parts))

    page_count = len(ocr_response.pages)
    pages_processed = ocr_response.usage_info.pages_processed
    doc_size = ocr_response.usage_info.doc_size_bytes
    logger.info(f"    Mistral OCR usage: {pages_processed} pages processed, {doc_size:,} bytes")

    return "\n\n".join(pages_text), page_count, pages_processed


async def _llamaparse_extract(file_data: bytes, filename: str, tier: str) -> tuple[str, int]:
    from llama_cloud import AsyncLlamaCloud

    api_key = os.environ.get("LLAMAPARSE_API_KEY")
    if not api_key:
        raise RuntimeError("LLAMAPARSE_API_KEY environment variable not set")

    client = AsyncLlamaCloud(api_key=api_key)

    result = await client.parsing.parse(
        upload_file=(filename, file_data, DOCX_MIME),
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

    # Fall back to plain text if markdown not available
    if not pages_text and result.text and result.text.pages:
        pages_text.extend(page.text for page in result.text.pages)

    page_count = len(pages_text)
    return "\n\n".join(pages_text), page_count


async def extract_llamaparse_fast(file_data: bytes, filename: str) -> tuple[str, int]:
    return await _llamaparse_extract(file_data, filename, "fast")


async def extract_llamaparse_cost_effective(file_data: bytes, filename: str) -> tuple[str, int]:
    return await _llamaparse_extract(file_data, filename, "cost_effective")


async def extract_llamaparse_agentic(file_data: bytes, filename: str) -> tuple[str, int]:
    return await _llamaparse_extract(file_data, filename, "agentic")


# $1.25 per 1,000 credits
LLAMAPARSE_CREDITS_PER_PAGE = {"fast": 1, "cost_effective": 3, "agentic": 10, "agentic_plus": 45}
LLAMAPARSE_DOLLAR_PER_CREDIT = 1.25 / 1000  # $0.00125


def estimate_mistral_ocr_cost(page_count: int) -> float:
    return page_count * 0.002


def estimate_llamaparse_cost(page_count: int, tier: str) -> float:
    credits_per_page = LLAMAPARSE_CREDITS_PER_PAGE.get(tier, 45)
    return page_count * credits_per_page * LLAMAPARSE_DOLLAR_PER_CREDIT


async def run_extraction(
    strategy: str,
    file_data: bytes,
    filename: str,
) -> ExtractionResult:

    start = time.perf_counter()
    error = None
    text = ""
    page_count = 0
    cost = 0.0

    try:
        match strategy:
            case "mistral_ocr":
                text, page_count, pages_processed = await asyncio.to_thread(extract_mistral_ocr, file_data)
                cost = estimate_mistral_ocr_cost(pages_processed)
            case "llama_fast":
                text, page_count = await extract_llamaparse_fast(file_data, filename)
                cost = estimate_llamaparse_cost(page_count, "fast")
            case "llama_cost_effective":
                text, page_count = await extract_llamaparse_cost_effective(file_data, filename)
                cost = estimate_llamaparse_cost(page_count, "cost_effective")
            case "llama_agentic":
                text, page_count = await extract_llamaparse_agentic(file_data, filename)
                cost = estimate_llamaparse_cost(page_count, "agentic")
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


def compute_chunk_quality_metrics(chunks: list[str]) -> dict[str, float]:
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


def compute_text_overlap(text_a: str, text_b: str) -> float:
    if not text_a or not text_b:
        return 0.0
    words_a = set(text_a.lower().split())
    words_b = set(text_b.lower().split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


def print_report(report: BenchmarkReport) -> None:
    strategies = report.strategies()
    filenames = report.filenames()

    print("\n" + "=" * 80)
    print("  DOCX EXTRACTION BENCHMARK REPORT")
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
            print(f"  {r.strategy:>14}", end="")
        print()
        print(f"  {'─' * 30}", end="")
        for _ in results_for_file:
            print(f"  {'─' * 14}", end="")
        print()

        # Basic metrics
        metrics = [
            ("Pages", lambda r: str(r.page_count)),
            ("Characters", lambda r: f"{r.char_count:,}"),
            ("Words", lambda r: f"{r.word_count:,}"),
            ("Lines", lambda r: f"{r.line_count:,}"),
            ("Chunks", lambda r: str(r.chunk_count)),
            ("Tables detected", lambda r: "Yes" if r.has_tables else "No"),
            ("Image references", lambda r: str(r.image_descriptions)),
            ("Extraction time", lambda r: f"{r.extract_seconds:.2f}s"),
            ("API cost", lambda r: f"${r.estimated_cost_usd:.4f}" if r.estimated_cost_usd > 0 else "—"),
            ("Error", lambda r: r.error[:50] if r.error else "—"),
        ]

        for label, fn in metrics:
            print(f"  {label:<30}", end="")
            for r in results_for_file:
                print(f"  {fn(r):>14}", end="")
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

        # Text overlap between strategies
        successful = [r for r in results_for_file if not r.error and r.text]
        if len(successful) > 1:
            print("\n  Word Overlap (Jaccard similarity):")
            for i, r_a in enumerate(successful):
                for r_b in successful[i + 1 :]:
                    overlap = compute_text_overlap(r_a.text, r_b.text)
                    print(f"    {r_a.strategy} ↔ {r_b.strategy}: {overlap:.1%}")

        # Save raw extracted text for manual inspection
        for r in results_for_file:
            if r.text and not r.error:
                out_path = Path(__file__).parent / f"docx_output_{r.strategy}.md"
                out_path.write_text(r.text, encoding="utf-8")
                print(f"\n  Raw output saved: {out_path.name}")

    print()


def save_report_json(report: BenchmarkReport, output_path: Path) -> None:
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
            "sample_chunks": r.chunks[:3] if r.chunks else [],
        }
        for r in report.results
    ]

    output_path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    print(f"\nJSON report saved to: {output_path}")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark DOCX extraction strategies")
    parser.add_argument(
        "--docx",
        type=str,
        action="append",
        help="DOCX file(s) to benchmark (default: tests/test-document.docx)",
    )
    parser.add_argument("--only", type=str, help="Run only these strategies (comma-separated)")
    parser.add_argument("--output", type=str, help="Save JSON report to this path")
    args = parser.parse_args()

    # Collect DOCX files
    docx_files: list[tuple[bytes, str]] = []

    if args.docx:
        for docx_path in args.docx:
            p = Path(docx_path)
            if p.exists():
                docx_files.append((p.read_bytes(), p.name))
            else:
                logger.warning(f"Skipping {docx_path}: not found")
    else:
        # Default: use test-document.docx
        default_path = Path(__file__).resolve().parents[1] / "test-document.docx"
        if default_path.exists():
            docx_files.append((default_path.read_bytes(), default_path.name))
        else:
            print(f"Default test file not found: {default_path}")
            print("Download it first or specify --docx PATH")
            sys.exit(1)

    # Determine strategies
    if args.only:
        strategies = [s.strip() for s in args.only.split(",")]
    else:
        strategies = []
        if os.environ.get("MISTRAL_API_KEY"):
            strategies.append("mistral_ocr")
        else:
            logger.warning("MISTRAL_API_KEY not set — skipping Mistral OCR")

        if os.environ.get("LLAMAPARSE_API_KEY"):
            strategies.append("llama_fast")
            strategies.append("llama_cost_effective")
            strategies.append("llama_agentic")
        else:
            logger.warning("LLAMAPARSE_API_KEY not set — skipping LlamaParse")

    if not strategies:
        print("No strategies available. Set MISTRAL_API_KEY and/or LLAMAPARSE_API_KEY.")
        sys.exit(1)

    print(f"\nStrategies: {', '.join(strategies)}")
    print(f"DOCX files: {len(docx_files)}")
    print(f"{'─' * 60}")

    report = BenchmarkReport()

    for file_data, filename in docx_files:
        file_size_kb = len(file_data) / 1024
        print(f"\n  Processing: {filename} ({file_size_kb:.0f} KB)")

        for strategy in strategies:
            print(f"    Running [{strategy}]...", end=" ", flush=True)
            result = await run_extraction(strategy, file_data, filename)
            report.add(result)
            status = "OK" if not result.error else f"FAILED: {result.error[:60]}"
            print(
                f"{result.extract_seconds:.2f}s — {result.word_count:,} words, {result.chunk_count} chunks — {status}"
            )

    print_report(report)

    if args.output:
        save_report_json(report, Path(args.output))


if __name__ == "__main__":
    asyncio.run(main())
