"""Generate synthetic legal-entity documents for the invoice-parsing preflight.

Writes a fixture set under tests/manual/fixtures/ — RU/BY/KZ company cards and
invoices plus deliberately hard cases (low-res scan, skewed photo, stamp over the
tax ID, multi-page, missing required field). Every document carries FAKE but
structurally-valid data; a <stem>.truth.json ground-truth file is written next to
each so `check_invoice_parsing.py --expect` can score parsing accuracy.

Binaries are gitignored — this script is the source of truth, rerun any time:
    python tests/manual/gen_invoice_fixtures.py
"""

import json
from pathlib import Path

import pymupdf
from PIL import Image, ImageFilter

FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FIX_DIR = Path(__file__).resolve().parent / "fixtures"
INK = (0.06, 0.06, 0.12)

PROFILE_FIELDS = (
    "legal_form",
    "entity_name",
    "tax_id",
    "kpp",
    "ogrn",
    "legal_address",
    "contact_email",
    "contact_name",
    "contact_phone",
)

TAXID_LABEL = {"ru_llc": "ИНН", "ru_ip": "ИНН", "by_llc": "УНП", "kz_llp": "БИН"}
OGRN_LABEL = {"ru_llc": "ОГРН", "ru_ip": "ОГРНИП"}
FORM_LABEL = {
    "ru_llc": "Общество с ограниченной ответственностью",
    "ru_ip": "Индивидуальный предприниматель",
    "by_llc": "Общество с ограниченной ответственностью",
    "kz_llp": "Товарищество с ограниченной ответственностью",
}

# ── company data — FAKE, structurally valid (digit counts match production rules) ──
RU_LLC = {
    "legal_form": "ru_llc",
    "entity_name": 'ООО "Ромашка-Сервис"',
    "tax_id": "7714123456",
    "kpp": "771401001",
    "ogrn": "1157746123456",
    "legal_address": "125009, г. Москва, ул. Тверская, д. 7, оф. 401",
    "contact_email": "buh@romashka-servis.ru",
    "contact_name": "Петрова Анна Сергеевна",
    "contact_phone": "+7 495 123-45-67",
}
RU_IP = {
    "legal_form": "ru_ip",
    "entity_name": "ИП Иванов Иван Иванович",
    "tax_id": "771412345678",
    "kpp": None,
    "ogrn": "315774600123456",
    "legal_address": "614000, г. Пермь, ул. Ленина, д. 50, кв. 12",
    "contact_email": "ivanov.ip@mail.ru",
    "contact_name": "Иванов Иван Иванович",
    "contact_phone": "+7 902 555-12-34",
}
BY_LLC = {
    "legal_form": "by_llc",
    "entity_name": 'ООО "БелТехноПром"',
    "tax_id": "190123456",
    "kpp": None,
    "ogrn": None,
    "legal_address": "220030, г. Минск, пр-т Независимости, д. 11, пом. 5",
    "contact_email": "info@beltechprom.by",
    "contact_name": "Сидорова Ольга Петровна",
    "contact_phone": "+375 17 123-45-67",
}
KZ_LLP = {
    "legal_form": "kz_llp",
    "entity_name": 'ТОО "КазСнабТрейд"',
    "tax_id": "150340012345",
    "kpp": None,
    "ogrn": None,
    "legal_address": "050000, г. Алматы, пр-т Абая, д. 150, оф. 20",
    "contact_email": "office@kazsnab.kz",
    "contact_name": "Ахметов Данияр Серикович",
    "contact_phone": "+7 727 350-10-20",
}
# Second party on two-party invoices — deliberately NOT the ground truth.
RU_BUYER = {
    "entity_name": 'ООО "Вектор Плюс"',
    "tax_id": "7733998877",
    "kpp": "773301001",
    "legal_address": "127015, г. Москва, ул. Новодмитровская, д. 2",
}

BANK_RU = [
    "Р/счёт: 40702810400000012345",
    'Банк: ПАО "СБЕРБАНК", г. Москва',
    "БИК: 044525225",
    "К/счёт: 30101810400000000225",
]
BANK_BY = ["Р/счёт: BY24ALFA30123456789000000000", 'Банк: ЗАО "Альфа-Банк", г. Минск', "БИК: ALFABY2X"]
BANK_KZ = ["ИИК: KZ123456789012345678", 'Банк: АО "Kaspi Bank", г. Алматы', "БИК: CASPKZKA"]


class Writer:
    def __init__(self, page, x=56, y=64, leading=17):
        self.page = page
        self.x0 = x
        self.y = y
        self.leading = leading
        self.marks: dict[str, float] = {}

    def line(self, text, *, size=10.5, bold=False, dy=None, mark=None, indent=0):
        self.page.insert_text(
            (self.x0 + indent, self.y),
            text,
            fontfile=FONT_BOLD if bold else FONT_REG,
            fontname="djvb" if bold else "djv",
            fontsize=size,
            color=INK,
        )
        if mark:
            self.marks[mark] = self.y
        self.y += self.leading if dy is None else dy

    def gap(self, dy=9):
        self.y += dy


def _new_page(doc):
    return doc.new_page(width=595, height=842)


def build_card(data, *, bank, omit=()):
    doc = pymupdf.open()
    w = Writer(_new_page(doc))
    w.line("КАРТОЧКА ПРЕДПРИЯТИЯ", size=15, bold=True, dy=28)
    w.line(f"Наименование: {data['entity_name']}", mark="name")
    w.line(f"Организационно-правовая форма: {FORM_LABEL[data['legal_form']]}", size=9.5)
    w.line(f"{TAXID_LABEL[data['legal_form']]}: {data['tax_id']}", mark="taxid")
    if data.get("kpp") and "kpp" not in omit:
        w.line(f"КПП: {data['kpp']}")
    if data.get("ogrn") and "ogrn" not in omit:
        w.line(f"{OGRN_LABEL[data['legal_form']]}: {data['ogrn']}")
    w.line(f"Юридический адрес: {data['legal_address']}", size=10)
    w.line(f"Телефон: {data['contact_phone']}")
    w.line(f"E-mail: {data['contact_email']}")
    w.line(f"Контактное лицо: {data['contact_name']}")
    w.gap()
    w.line("Банковские реквизиты:", bold=True)
    for b in bank:
        w.line(b, size=9.5)
    return doc, w


def _invoice_parties(w, supplier, buyer, bank):
    w.line("Поставщик:", bold=True)
    w.line(supplier["entity_name"], indent=12)
    tax = f"{TAXID_LABEL[supplier['legal_form']]}: {supplier['tax_id']}"
    if supplier.get("kpp"):
        tax += f"   КПП: {supplier['kpp']}"
    if supplier.get("ogrn"):
        tax += f"   {OGRN_LABEL[supplier['legal_form']]}: {supplier['ogrn']}"
    w.line(tax, indent=12, mark="taxid")
    w.line(f"Адрес: {supplier['legal_address']}", indent=12, size=10)
    w.line(f"Тел.: {supplier['contact_phone']}   E-mail: {supplier['contact_email']}", indent=12, size=10)
    for b in bank:
        w.line(b, indent=12, size=9)
    w.gap()
    w.line("Покупатель:", bold=True)
    w.line(buyer["entity_name"], indent=12)
    w.line(f"ИНН: {buyer['tax_id']}   КПП: {buyer['kpp']}", indent=12)
    w.line(f"Адрес: {buyer['legal_address']}", indent=12, size=10)


def _invoice_items(w):
    w.line("№    Наименование работ, услуг               Кол-во     Цена        Сумма", size=9, bold=True)
    w.line("1    Услуги связи (тариф «Бизнес»), 1 мес.       1      29 000,00   29 000,00", size=9)
    w.gap(6)
    w.line("Итого к оплате: 29 000,00 руб.", bold=True)
    w.line("Без НДС", size=9)


def build_invoice(supplier, buyer, *, bank, pages=1):
    doc = pymupdf.open()
    w = Writer(_new_page(doc))
    w.line("СЧЁТ НА ОПЛАТУ № 156 от 14.05.2026 г.", size=14, bold=True, dy=26)
    if pages == 1:
        _invoice_parties(w, supplier, buyer, bank)
        w.gap()
        _invoice_items(w)
        return doc, w
    # Multi-page: items on page 1, реквизиты pushed to page 2.
    _invoice_items(w)
    w2 = Writer(_new_page(doc))
    w2.line("Реквизиты сторон", size=13, bold=True, dy=24)
    _invoice_parties(w2, supplier, buyer, bank)
    return doc, w2


def _rasterize(doc, dpi, page=0):
    pix = doc[page].get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def make_lowres_scan(doc, path):
    img = _rasterize(doc, 105).convert("L")
    w, h = img.size
    degraded = img.resize((int(w * 0.5), int(h * 0.5)), Image.BICUBIC).resize(
        (int(w * 0.78), int(h * 0.78)), Image.BICUBIC
    )
    noise = Image.effect_noise(degraded.size, 34)
    noisy = Image.blend(degraded, noise, 0.13).filter(ImageFilter.GaussianBlur(0.7))
    noisy.convert("RGB").save(str(path), "JPEG", quality=37)


def make_skew_photo(doc, path):
    img = _rasterize(doc, 150)
    rotated = img.rotate(-6.5, expand=True, fillcolor=(244, 243, 240), resample=Image.BICUBIC)
    rotated.save(str(path), "JPEG", quality=70)


def make_stamp_png(path):
    doc, w = build_card(RU_LLC, bank=BANK_RU)
    page = doc[0]
    y = w.marks["taxid"]
    for inset in (0, 6):
        page.draw_oval(
            pymupdf.Rect(58 + inset, y - 16 + inset * 0.4, 214 - inset, y + 8 - inset * 0.4),
            color=(0.10, 0.20, 0.55),
            width=1.8,
            stroke_opacity=0.6,
        )
    page.insert_text(
        (88, y - 1),
        "ОПЛАЧЕНО",
        fontfile=FONT_BOLD,
        fontname="djvb",
        fontsize=10,
        color=(0.10, 0.20, 0.55),
        fill_opacity=0.6,
    )
    _rasterize(doc, 150).save(str(path), "PNG")


def write_truth(stem, data):
    truth = {k: data.get(k) for k in PROFILE_FIELDS}
    (FIX_DIR / f"{stem}.truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2))


def main():
    FIX_DIR.mkdir(parents=True, exist_ok=True)
    made = []

    for stem, data, bank in [
        ("ru_llc_card", RU_LLC, BANK_RU),
        ("ru_ip_card", RU_IP, BANK_RU),
        ("by_llc_card", BY_LLC, BANK_BY),
        ("kz_llp_card", KZ_LLP, BANK_KZ),
    ]:
        doc, _ = build_card(data, bank=bank)
        doc.save(str(FIX_DIR / f"{stem}.pdf"))
        write_truth(stem, data)
        made.append(f"{stem}.pdf")

    # Invoices carry no "Контактное лицо" line — truth must reflect the document.
    invoice_truth = {**RU_LLC, "contact_name": None}

    doc, _ = build_invoice(RU_LLC, RU_BUYER, bank=BANK_RU)
    doc.save(str(FIX_DIR / "ru_llc_invoice_twoparty.pdf"))
    write_truth("ru_llc_invoice_twoparty", invoice_truth)
    made.append("ru_llc_invoice_twoparty.pdf  (hard: two parties, supplier is truth)")

    doc, _ = build_card(RU_LLC, bank=BANK_RU)
    make_lowres_scan(doc, FIX_DIR / "ru_llc_scan_lowres.jpg")
    write_truth("ru_llc_scan_lowres", RU_LLC)
    made.append("ru_llc_scan_lowres.jpg  (hard: noisy low-res scan)")

    doc, _ = build_card(RU_LLC, bank=BANK_RU)
    make_skew_photo(doc, FIX_DIR / "ru_llc_photo_skew.jpg")
    write_truth("ru_llc_photo_skew", RU_LLC)
    made.append("ru_llc_photo_skew.jpg  (hard: skewed photo)")

    make_stamp_png(FIX_DIR / "ru_llc_stamp_over_inn.png")
    write_truth("ru_llc_stamp_over_inn", RU_LLC)
    made.append("ru_llc_stamp_over_inn.png  (hard: stamp occludes ИНН/КПП)")

    doc, _ = build_invoice(RU_LLC, RU_BUYER, bank=BANK_RU, pages=2)
    doc.save(str(FIX_DIR / "ru_llc_invoice_multipage.pdf"))
    write_truth("ru_llc_invoice_multipage", invoice_truth)
    made.append("ru_llc_invoice_multipage.pdf  (hard: реквизиты on page 2)")

    doc, _ = build_card(RU_LLC, bank=BANK_RU, omit=("kpp",))
    doc.save(str(FIX_DIR / "ru_llc_card_missing_kpp.pdf"))
    write_truth("ru_llc_card_missing_kpp", {**RU_LLC, "kpp": None})
    made.append("ru_llc_card_missing_kpp.pdf  (edge: required КПП absent)")

    print(f"Wrote {len(made)} fixtures + truth JSONs to {FIX_DIR}")
    for name in made:
        print(f"  - {name}")


if __name__ == "__main__":
    main()
