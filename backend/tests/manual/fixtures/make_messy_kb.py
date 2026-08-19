import io
import sys
import zipfile
from pathlib import Path

PRICES = [
    ("Услуга", "Цена, ₽", "Длительность"),
    ("Женская стрижка", "2500", "60 мин"),
    ("Мужская стрижка", "1500", "40 мин"),
    ("Окрашивание", "4500", "180 мин"),
    ("Мелирование", "5200", "180 мин"),
    ("Укладка", "1800", "45 мин"),
    ("Маникюр", "2200", "90 мин"),
]

MATERIALS = [
    ("Позиция", "Условие"),
    ("Окрашивание", "краска НЕ входит в стоимость, от 1200 ₽ дополнительно"),
    ("Мелирование", "краска НЕ входит в стоимость, от 1600 ₽ дополнительно"),
    ("Маникюр", "покрытие гель-лаком оплачивается отдельно, 900 ₽"),
]

HOURS = [
    ("День", "Часы"),
    ("Пн–Пт", "09:00–21:00"),
    ("Сб–Вс", "10:00–20:00"),
    ("Праздничные дни", "по записи"),
]

MASTERS = [("Мастер", "Специализация", "Стаж", "Комментарий")] + [
    (
        f"Мастер {i}",
        ["стрижки", "окрашивание", "маникюр", "укладки", "уход"][i % 5],
        f"{2 + i % 15} лет",
        "принимает по записи, работает посменно, уточняйте свободные окна у администратора",
    )
    for i in range(1, 61)
]

FAQ = [("Вопрос", "Ответ")] + [
    (
        f"Вопрос клиента №{i}",
        "Администратор уточнит детали при записи. Мы работаем по предварительной записи, "
        "переносы возможны не позднее чем за сутки до визита.",
    )
    for i in range(1, 61)
]

SHEETS = [
    ("Прайс", PRICES),
    ("Мастера", MASTERS),
    ("Частые вопросы", FAQ),
    ("Расходные материалы", MATERIALS),
    ("Часы работы", HOURS),
]


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sheet_xml(rows: list[tuple[str, ...]]) -> str:
    body = []
    for r, row in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{chr(65 + c)}{r}" t="inlineStr"><is><t>{escape(value)}</t></is></c>' for c, value in enumerate(row)
        )
        body.append(f'<row r="{r}">{cells}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(body)}</sheetData></worksheet>"
    )


def build_workbook() -> bytes:
    sheets_xml = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(SHEETS, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheets_xml}</sheets></workbook>"
    )
    rels = "".join(
        f'<Relationship Id="rId{i}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(SHEETS) + 1)
    )
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(SHEETS) + 1)
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{overrides}</Types>",
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        )
        z.writestr("xl/workbook.xml", workbook)
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rels}</Relationships>",
        )
        for i, (_, rows) in enumerate(SHEETS, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", sheet_xml(rows))
    return buffer.getvalue()


def build_markdown() -> str:
    lines = ["# Салон красоты «Ирис»", "", "## Прайс", ""]
    lines += [f"- {name} — {price} ₽ ({duration})" for name, price, duration in PRICES[1:]]
    lines += ["", "## Мастера", ""]
    lines += [f"- {n}: {spec}, стаж {exp}. {note}" for n, spec, exp, note in MASTERS[1:]]
    lines += ["", "## Частые вопросы", ""]
    lines += [f"- {q} {a}" for q, a in FAQ[1:]]
    lines += ["", "## Расходные материалы", ""]
    lines += [f"- {item}: {rule}" for item, rule in MATERIALS[1:]]
    lines += ["", "## Часы работы", ""]
    lines += [f"- {day}: {hours}" for day, hours in HOURS[1:]]
    return "\n".join(lines) + "\n"


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    (out / "salon_price_list.xlsx").write_bytes(build_workbook())
    (out / "salon_price_list.md").write_text(build_markdown(), encoding="utf-8")
    print(f"wrote {out / 'salon_price_list.xlsx'} and {out / 'salon_price_list.md'}")


if __name__ == "__main__":
    main()
