import ast
import inspect
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import docx
import openpyxl
import orjson
import pytest
from openai.types.chat import ChatCompletion

from src.ai.agents.kb_qualifier_agent import kb_qualifier_agent
from src.ai.models import KB_QUALIFIER_MODEL
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.infrastructure.generation import generation_model_name
from src.infrastructure.storage import save_file
from src.services import knowledge_extraction
from src.services.knowledge import indexable_payload
from src.services.knowledge_backends import FakeKnowledgeBackend
from src.services.knowledge_extraction import (
    ARCHIVE_SCAN_CHUNK,
    DOCX_MAX_UNCOMPRESSED,
    EXTRACTORS,
    MARKDOWN_CONTENT_TYPE,
    MAX_EXTRACTED_CHARS,
    MIN_EXTRACTED_CHARS,
    ExtractionOutcomeEnum,
    archive_within_budget,
    extract,
    markdown_payload,
)
from src.taskiq.tasks.knowledge import process_knowledge_document_task

SCAN_PDF_BYTES = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXTRACTION_MODULE = "src.services.knowledge_extraction"
EXTRACTION_ENTRY_POINTS = frozenset({"extract", "extract_off_loop"})
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CONFIGURED_KB_MODEL = kb_qualifier_agent.model


def build_xlsx() -> bytes:
    workbook = openpyxl.Workbook()
    price = workbook.active
    price.title = "Прайс"
    price.append(["Услуга", "Цена, ₽", "Минут"])
    price.append(["Окрашивание", 4500, 180])
    price.append(["Маникюр", 2200.0, 90])
    terms = workbook.create_sheet("Условия")
    terms.append(["Позиция", "Условие"])
    terms.append(["Окрашивание", "краска НЕ входит, от 1200 ₽"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_docx() -> bytes:
    document = docx.Document()
    document.add_paragraph("Прайс салона «Ирис»")
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "Услуга"
    table.rows[0].cells[1].text = "Цена"
    table.rows[1].cells[0].text = "Окрашивание"
    table.rows[1].cells[1].text = "4500 ₽, краска отдельно от 1200 ₽"
    document.add_paragraph("Работаем ежедневно с 9 до 21.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_a_spreadsheet_keeps_sheet_names_and_headers_with_every_value():
    text = extract("прайс.xlsx", build_xlsx()).text

    assert "## Прайс" in text
    assert "## Условия" in text
    assert "Услуга: Окрашивание; Цена, ₽: 4500; Минут: 180" in text
    assert "Цена, ₽: 2200;" in text
    assert "краска НЕ входит, от 1200 ₽" in text


def test_a_word_table_survives_with_its_headers():
    text = extract("прайс.docx", build_docx()).text

    assert "Прайс салона «Ирис»" in text
    assert "Услуга: Окрашивание; Цена: 4500 ₽, краска отдельно от 1200 ₽" in text
    assert "Работаем ежедневно с 9 до 21." in text


def test_garbage_bytes_fall_back_instead_of_raising():
    assert extract("битый.xlsx", b"PK\x03\x04not really a zip").text is None
    assert extract("битый.docx", b"\x00\x01\x02").text is None


def test_tiny_yield_is_treated_as_unextractable():
    workbook = openpyxl.Workbook()
    workbook.active.append(["x"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    assert extract("почти-пустой.xlsx", buffer.getvalue()).text is None
    assert MIN_EXTRACTED_CHARS > 0


def test_unknown_extensions_are_not_extracted():
    assert extract("файл.zip", b"PK\x03\x04").text is None


@pytest.mark.parametrize(
    ("filename", "content_type", "builder"),
    [("прайс лист.xlsx", XLSX_CONTENT_TYPE, build_xlsx), ("прайс.docx", DOCX_CONTENT_TYPE, build_docx)],
)
async def test_binary_uploads_reach_the_store_as_normalized_markdown(
    db_session,
    monkeypatch,
    filename,
    content_type,
    builder,
):
    async def stamp(text: str) -> str:
        return text + "\n<!--normalized-->"

    monkeypatch.setattr("src.services.knowledge.normalize_knowledge_text", stamp)
    doc = SimpleNamespace(id=uuid4(), filename=filename, content_type=content_type)

    payload = await indexable_payload(doc.filename, doc.content_type, doc.id, builder())

    assert payload.content_type == MARKDOWN_CONTENT_TYPE
    assert payload.filename.endswith(".md")
    assert "4500" in payload.data.decode("utf-8")
    assert payload.data.decode("utf-8").endswith("<!--normalized-->")


@pytest.mark.parametrize("data", [SCAN_PDF_BYTES, b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"], ids=["ascii", "binary"])
async def test_a_scan_upload_keeps_its_original_bytes_and_type(db_session, monkeypatch, data):
    normalize = AsyncMock(return_value="changed PDF")
    monkeypatch.setattr("src.services.knowledge.normalize_knowledge_text", normalize)
    doc = SimpleNamespace(id=uuid4(), filename="скан.pdf", content_type="application/pdf")

    payload = await indexable_payload(doc.filename, doc.content_type, doc.id, data)

    assert payload.data == data
    assert payload.filename == "скан.pdf"
    assert payload.content_type == "application/pdf"
    normalize.assert_not_awaited()


async def test_normalization_failure_still_ships_the_extracted_markdown(db_session, monkeypatch):
    async def broken(text: str) -> str:
        raise RuntimeError("agent down")

    monkeypatch.setattr("src.services.knowledge.normalize_knowledge_text", broken)
    doc = SimpleNamespace(id=uuid4(), filename="прайс.xlsx", content_type=XLSX_CONTENT_TYPE)

    payload = await indexable_payload(doc.filename, doc.content_type, doc.id, build_xlsx())

    assert payload.content_type == MARKDOWN_CONTENT_TYPE
    assert "4500" in payload.data.decode("utf-8")


async def test_text_files_keep_their_identity_exactly_as_before(db_session, monkeypatch):
    async def stamp(text: str) -> str:
        return text + " ½"

    monkeypatch.setattr("src.services.knowledge.normalize_knowledge_text", stamp)
    doc = SimpleNamespace(id=uuid4(), filename="заметки.md", content_type="text/markdown")

    payload = await indexable_payload(doc.filename, doc.content_type, doc.id, "Стрижка 2000 ₽.".encode())

    assert payload.filename == "заметки.md"
    assert payload.content_type == "text/markdown"
    assert payload.data.decode("utf-8") == "Стрижка 2000 ₽. ½"


@pytest.mark.parametrize("mode", ["success", "validation_repair", "invalid", "timeout"])
async def test_the_store_receives_markdown_not_the_workbook(db_session, create_knowledge_document, monkeypatch, mode):
    requests = []

    async def respond(**request):
        requests.append(request)
        if mode == "timeout":
            raise TimeoutError()
        links = (
            [{"fact_line": 1, "qualifier_line": 5}]
            if mode == "success" or (mode == "validation_repair" and len(requests) == 2)
            else "invalid"
        )
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-qualifier",
                "object": "chat.completion",
                "created": 0,
                "model": request["model"],
                "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call-qualifier",
                                    "type": "function",
                                    "function": {
                                        "name": request["tools"][0]["function"]["name"],
                                        "arguments": orjson.dumps({"links": links}).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        )

    monkeypatch.setattr(CONFIGURED_KB_MODEL.client.chat.completions, "create", respond)
    doc = await create_knowledge_document(
        filename="прайс.xlsx",
        content_type=XLSX_CONTENT_TYPE,
        status=KnowledgeDocumentStatusEnum.PROCESSING,
    )
    await save_file(doc.storage_key, build_xlsx(), XLSX_CONTENT_TYPE)

    with kb_qualifier_agent.override(model=CONFIGURED_KB_MODEL):
        result = await process_knowledge_document_task(str(doc.id), str(doc.workspace_id))
    assert result == {"status": "success"}
    await db_session.refresh(doc)
    assert doc.status is KnowledgeDocumentStatusEnum.READY

    stored_name, stored_bytes = FakeKnowledgeBackend._read_file(doc.vector_store_file_id)
    condition = "- Позиция: Окрашивание; Условие: краска НЕ входит, от 1200 ₽"
    expected = (
        "## Прайс\n"
        "- Услуга: Окрашивание; Цена, ₽: 4500; Минут: 180\n"
        + (f"{condition}\n" if mode in ("success", "validation_repair") else "")
        + "- Услуга: Маникюр; Цена, ₽: 2200; Минут: 90\n\n"
        + f"## Условия\n{condition}"
    )
    assert stored_name == "прайс.md"
    assert stored_bytes.decode("utf-8") == expected
    assert len(requests) == (2 if mode in ("validation_repair", "invalid") else 1)
    for request in requests:
        assert request["model"] == generation_model_name(KB_QUALIFIER_MODEL)
        assert request["reasoning_effort"] == "low"


def test_an_oversized_extraction_is_truncated_rather_than_thrown_away(monkeypatch):
    workbook = build_xlsx()
    huge = "\n".join("Услуга: строка; Цена, ₽: 100" for _ in range(MAX_EXTRACTED_CHARS))
    monkeypatch.setitem(EXTRACTORS, ".xlsx", lambda data: huge)

    text = extract("огромный.xlsx", workbook).text

    assert text is not None
    assert len(text) <= MAX_EXTRACTED_CHARS
    assert text.endswith("Услуга: строка; Цена, ₽: 100")
    assert "Услуга: строка" in text


def test_a_real_catalogue_is_never_downgraded_to_the_raw_workbook():
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Наименование", "Артикул", "Цена, ₽"])
    for index in range(50_000):
        sheet.append([f"Услуга номер {index}", f"ART-{index:05d}", 1000 + index])
    buffer = io.BytesIO()
    workbook.save(buffer)

    text = extract("каталог.xlsx", buffer.getvalue()).text

    assert text is not None
    assert "Наименование: Услуга номер 0; Артикул: ART-00000; Цена, ₽: 1000" in text


ROW_TEMPLATE = '<row r="1"><c r="A1" t="inlineStr"><is><t>' + "а" * 4000 + "</t></is></c></row>"
BOMB_ROWS = 6000


def build_bomb_xlsx() -> bytes:
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + ROW_TEMPLATE * BOMB_ROWS
        + "</sheetData></worksheet>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buffer.getvalue()


def build_merged_note_docx() -> bytes:
    document = docx.Document()
    body = document.add_table(rows=2, cols=3)
    for index, title in enumerate(("Услуга", "Цена", "Длительность")):
        body.rows[0].cells[index].text = title
    body.rows[1].cells[0].text = "Окрашивание"
    body.rows[1].cells[1].text = "4500 ₽"
    body.rows[1].cells[2].text = "3 ч"
    note_row = body.add_row()
    merged = note_row.cells[0].merge(note_row.cells[2])
    merged.text = "Краска НЕ входит в стоимость, от 1200 ₽"
    document.add_paragraph("Салон работает ежедневно с девяти утра до девяти вечера без перерыва.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_banner_xlsx() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["ПРАЙС-ЛИСТ САЛОНА «ИРИС» НА АВГУСТ 2026", None, None])
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=3)
    sheet.append(["Услуга", "Цена, ₽", "Минут"])
    sheet.append(["Окрашивание", 4500, 180])
    sheet.append(["Маникюр", 2200, 90])
    sheet.append(["Стрижка", 1500, 60])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_merged_category_xlsx() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Категория", "Вариант", "Цена, ₽"])
    sheet.append(["Окрашивание", "один тон", 4500])
    sheet.append([None, "мелирование", 6500])
    sheet.merge_cells(start_row=2, start_column=1, end_row=3, end_column=1)
    hidden = workbook.create_sheet("Черновик")
    hidden.append(["Услуга", "Цена, ₽"])
    hidden.append(["СТАРАЯ ЦЕНА окрашивание", 3000])
    hidden.sheet_state = "hidden"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_header_footer_docx() -> bytes:
    document = docx.Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Салон «Ирис», Тверская 12, ежедневно 9-21"
    section.footer.paragraphs[0].text = "Запись по телефону, перенос не позднее чем за сутки"
    document.add_paragraph("Окрашивание в один тон — 4500 рублей за процедуру.")
    document.add_paragraph("Краска оплачивается отдельно, от 1200 рублей за упаковку.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_a_decompression_bomb_is_rejected_before_it_is_parsed():
    bomb = build_bomb_xlsx()

    assert len(bomb) < DOCX_MAX_UNCOMPRESSED
    assert extract("бомба.xlsx", bomb).text is None
    assert archive_within_budget(bomb, DOCX_MAX_UNCOMPRESSED) is False


def test_an_ordinary_workbook_passes_the_archive_budget():
    assert archive_within_budget(build_xlsx(), DOCX_MAX_UNCOMPRESSED) is True
    assert DOCX_MAX_UNCOMPRESSED > ARCHIVE_SCAN_CHUNK


def test_a_merged_note_row_is_never_labelled_as_a_price_or_a_duration():
    text = extract("прайс.docx", build_merged_note_docx()).text

    assert "- Краска НЕ входит в стоимость, от 1200 ₽" in text
    assert "Цена: Краска НЕ входит" not in text
    assert "Длительность: Краска НЕ входит" not in text
    assert "Услуга: Окрашивание; Цена: 4500 ₽; Длительность: 3 ч" in text


def build_partial_merge_docx() -> bytes:
    document = docx.Document()
    table = document.add_table(rows=2, cols=3)
    for index, title in enumerate(("Услуга", "Цена", "Длительность")):
        table.rows[0].cells[index].text = title
    spanned = table.rows[1].cells[0].merge(table.rows[1].cells[1])
    spanned.text = "Окрашивание в один тон"
    table.rows[1].cells[2].text = "3 ч"
    document.add_paragraph("Салон работает ежедневно с девяти утра до девяти вечера без перерыва.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_a_partially_merged_cell_never_shifts_later_columns_onto_the_wrong_header():
    text = extract("прайс.docx", build_partial_merge_docx()).text

    assert "- Услуга: Окрашивание в один тон; Длительность: 3 ч" in text
    assert "Цена: 3 ч" not in text


def test_the_budget_guard_is_wired_into_extraction_not_merely_defined(monkeypatch):
    document = build_docx()

    monkeypatch.setattr("src.services.knowledge_extraction.DOCX_MAX_UNCOMPRESSED", 512)

    assert archive_within_budget(document, 512) is False
    assert extract("прайс.docx", document).outcome is ExtractionOutcomeEnum.ARCHIVE_TOO_LARGE


def test_a_spreadsheet_needs_no_decompression_budget_because_it_streams():
    row = '<row r="1"><c r="A1" t="inlineStr"><is><t>' + "а" * 4000 + "</t></is></c></row>"
    payload = (
        '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + row * BOMB_ROWS + "</sheetData></worksheet>"
    )
    plain = io.BytesIO()
    openpyxl.Workbook().save(plain)
    bomb = io.BytesIO()
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            body = payload.encode() if item.filename == "xl/worksheets/sheet1.xml" else source.read(item.filename)
            target.writestr(item, body)

    data = bomb.getvalue()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        uncompressed = sum(info.file_size for info in archive.infolist())

    assert uncompressed > 40 * 1024 * 1024
    assert len(data) < 256 * 1024

    result = extract("бомба.xlsx", data)

    assert result.outcome is not ExtractionOutcomeEnum.ARCHIVE_TOO_LARGE
    assert result.text is not None
    assert len(result.text) <= MAX_EXTRACTED_CHARS


def test_a_title_banner_does_not_become_the_header_row():
    text = extract("прайс.xlsx", build_banner_xlsx()).text

    assert "- ПРАЙС-ЛИСТ САЛОНА «ИРИС» НА АВГУСТ 2026" in text
    assert "Услуга: Окрашивание; Цена, ₽: 4500; Минут: 180" in text
    assert "ПРАЙС-ЛИСТ САЛОНА «ИРИС» НА АВГУСТ 2026: Услуга" not in text


def test_a_hidden_draft_sheet_never_reaches_the_store():
    text = extract("прайс.xlsx", build_merged_category_xlsx()).text

    assert "Черновик" not in text
    assert "СТАРАЯ ЦЕНА" not in text


def test_document_headers_and_footers_are_kept():
    text = extract("прайс.docx", build_header_footer_docx()).text

    assert "Салон «Ирис», Тверская 12, ежедневно 9-21" in text
    assert "Запись по телефону, перенос не позднее чем за сутки" in text
    assert text.count("Салон «Ирис», Тверская 12, ежедневно 9-21") == 1


def test_markdown_payload_names_survive_odd_filenames():
    payload = markdown_payload("Прайс (август).XLSX", "текст")

    assert payload.filename == "Прайс (август).md"
    assert payload.content_type == MARKDOWN_CONTENT_TYPE


def build_merge_geometry_attack(ref: str, rows: int = 40) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Услуга", "Цена, ₽"])
    for index in range(rows):
        sheet.append([f"Окрашивание вариант {index} с длинным описанием услуги", 4500 + index])
    plain = io.BytesIO()
    workbook.save(plain)

    injected = io.BytesIO()
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(injected, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            body = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                body = body.replace(
                    b"</worksheet>",
                    f'<mergeCells count="1"><mergeCell ref="{ref}"/></mergeCells></worksheet>'.encode(),
                )
            target.writestr(item, body)
    return injected.getvalue()


def test_extraction_never_runs_on_the_event_loop():
    module = Path(inspect.getfile(knowledge_extraction)).resolve()
    root = module.parents[1]
    importers = []
    on_loop = []
    for path in root.rglob("*.py"):
        if path == module:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == EXTRACTION_MODULE
            for alias in node.names
        } & EXTRACTION_ENTRY_POINTS
        if not imported:
            continue
        importers.append(str(path.relative_to(root)))
        off_loop = {
            id(arg)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "to_thread"
            for arg in node.args
        }
        on_loop.extend(
            f"{path.relative_to(root)}:{ref.lineno} calls extract on the event loop"
            for ref in ast.walk(tree)
            if isinstance(ref, ast.Call) and getattr(ref.func, "id", "") == "extract" and id(ref.func) not in off_loop
        )

    assert importers
    assert on_loop == []
