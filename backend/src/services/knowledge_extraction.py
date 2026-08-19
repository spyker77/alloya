import asyncio
import io
import logging
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

import docx
import openpyxl
from docx.table import Table
from docx.text.paragraph import Paragraph

logger = logging.getLogger(__name__)

MARKDOWN_CONTENT_TYPE = "text/markdown"
MIN_EXTRACTED_CHARS = 80
MAX_EXTRACTED_CHARS = 300_000
DOCX_MAX_UNCOMPRESSED = 16 * 1024 * 1024
ARCHIVE_SCAN_CHUNK = 512 * 1024
EXTRACTION_DEADLINE = 30.0


async def extract_off_loop(filename: str, data: bytes) -> Extraction:
    return await asyncio.to_thread(extract, filename, data)


class ExtractionOutcomeEnum(StrEnum):
    EXTRACTED = "extracted"
    TRUNCATED = "truncated"
    NOT_EXTRACTABLE = "not_extractable"
    ARCHIVE_TOO_LARGE = "archive_too_large"
    PARSE_FAILED = "parse_failed"
    YIELD_TOO_LOW = "yield_too_low"


@dataclass(frozen=True)
class Extraction:
    text: str | None
    outcome: ExtractionOutcomeEnum


@dataclass(frozen=True)
class IndexablePayload:
    data: bytes
    filename: str
    content_type: str


def archive_within_budget(data: bytes, budget: int) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            total = 0
            for info in archive.infolist():
                with archive.open(info) as member:
                    while chunk := member.read(ARCHIVE_SCAN_CHUNK):
                        total += len(chunk)
                        if total > budget:
                            return False
    except Exception:
        return False
    return True


def distinct_values(row: list[str]) -> list[str]:
    return [cell.strip() for cell in row if cell.strip()]


def docx_row_values(row: object) -> list[str]:
    values = []
    previous = None
    for cell in row.cells:
        values.append("" if cell._tc is previous else cell.text)
        previous = cell._tc
    return values


def extract_docx(data: bytes) -> str | None:
    document = docx.Document(io.BytesIO(data))
    lines: list[str] = []
    seen_surrounds: set[str] = set()
    for section in document.sections:
        for surround in (section.header, section.footer):
            for paragraph in surround.paragraphs:
                text = paragraph.text.strip()
                if text and text not in seen_surrounds:
                    seen_surrounds.add(text)
                    lines.append(text)
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            if block.text.strip():
                lines.append(block.text.strip())
        elif isinstance(block, Table):
            lines.extend(table_lines([docx_row_values(row) for row in block.rows]))
    return "\n".join(lines) or None


def extract_xlsx(data: bytes) -> str | None:
    workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    lines: list[str] = []
    for sheet in workbook.worksheets:
        if sheet.sheet_state != "visible":
            continue
        rows = [
            [cell_text(value) for value in row]
            for row in sheet.iter_rows(values_only=True)
            if any(value is not None for value in row)
        ]
        if not rows:
            continue
        lines.append(f"## {sheet.title}")
        lines.extend(table_lines(rows))
        lines.append("")
    return "\n".join(lines).strip() or None


def cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def table_lines(rows: list[list[str]]) -> list[str]:
    remaining = [row for row in rows if distinct_values(row)]
    lines: list[str] = []
    while len(remaining) > 1 and len(set(distinct_values(remaining[0]))) == 1:
        lines.append("- " + distinct_values(remaining[0])[0])
        remaining = remaining[1:]
    if not remaining:
        return lines
    header, body = remaining[0], remaining[1:]
    if not body:
        return [*lines, "- " + "; ".join(distinct_values(header))]
    for row in body:
        values = distinct_values(row)
        if len(set(values)) == 1:
            lines.append("- " + values[0])
            continue
        pairs = []
        for index, cell in enumerate(row):
            text = cell.strip()
            if not text:
                continue
            title = header[index].strip() if index < len(header) else ""
            pairs.append(f"{title}: {text}" if title and title != text else text)
        if pairs:
            lines.append("- " + "; ".join(pairs))
    return lines


EXTRACTORS = {".docx": extract_docx, ".xlsx": extract_xlsx}


def extract(filename: str, data: bytes) -> Extraction:
    suffix = PurePosixPath(filename).suffix.lower()
    extractor = EXTRACTORS.get(suffix)
    if extractor is None:
        return Extraction(None, ExtractionOutcomeEnum.NOT_EXTRACTABLE)
    if suffix == ".docx" and not archive_within_budget(data, DOCX_MAX_UNCOMPRESSED):
        logger.warning(f"{filename} decompresses past {DOCX_MAX_UNCOMPRESSED} bytes — indexing the original bytes")
        return Extraction(None, ExtractionOutcomeEnum.ARCHIVE_TOO_LARGE)
    try:
        text = extractor(data)
    except Exception:
        logger.exception(f"Extraction failed for {filename} — indexing the original bytes")
        return Extraction(None, ExtractionOutcomeEnum.PARSE_FAILED)
    if text is None or len(text.strip()) < MIN_EXTRACTED_CHARS:
        logger.info(f"Extraction yield too low for {filename} — indexing the original bytes")
        return Extraction(None, ExtractionOutcomeEnum.YIELD_TOO_LOW)
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS].rsplit("\n", 1)[0]
        logger.warning(
            f"Extraction of {filename} exceeded {MAX_EXTRACTED_CHARS} chars — indexing the first {len(text)}; "
            "the tail of this document is not searchable, ask the customer to split it"
        )
        return Extraction(text, ExtractionOutcomeEnum.TRUNCATED)
    return Extraction(text, ExtractionOutcomeEnum.EXTRACTED)


def markdown_payload(filename: str, text: str) -> IndexablePayload:
    stem = PurePosixPath(filename).stem or "document"
    return IndexablePayload(text.encode("utf-8"), f"{stem}.md", MARKDOWN_CONTENT_TYPE)
