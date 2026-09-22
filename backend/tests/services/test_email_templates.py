import re
from pathlib import Path

import pytest

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallDirectionEnum, SentimentEnum
from src.services.email import (
    DIRECTION_RU,
    EMAIL_DARK_PALETTE,
    EMAIL_PALETTE,
    SENTIMENT_RU,
    TEMPLATE_DIR,
    WORKSPACE_ROLE_RU,
    _render,
)

CONTEXTS = {
    "verify_email.html": {
        "verify_url": "#",
        "expires_in_hours": 24,
        "expiry_label": "часа",
    },
    "password_reset.html": {
        "reset_url": "#",
        "expires_in_minutes": 30,
        "expiry_label": "минут",
    },
    "invitation.html": {
        "workspace_name": "ООО «Тест»",
        "inviter_name": "Иван",
        "role": "Администратор",
        "expires_at": "20 августа 2026",
        "invite_url": "#",
        "invite_code": "CODE",
        "max_uses": 3,
        "max_uses_label": "участника",
    },
    "erasure_confirmation.html": {
        "heading": "Удаление данных продолжается",
        "workspace_name": "ООО «Тест»",
        "phone_number": "+79991234567",
        "erasure_date": "14 августа 2026",
        "requested_by": "a@b.ru",
        "calls_deleted": 1,
        "recordings_deleted": 1,
        "recordings_deferred": 1,
        "campaigns_scrubbed": 0,
    },
    "call_details.html": {
        "assistant_name": "Алиса",
        "call_date": "14 августа",
        "counterparty_number": "+79991234567",
        "direction": "Входящий",
        "duration": "1 мин",
        "sentiment_label": "Позитивное",
        "summary": "Итог.",
        "recording_url": "#",
        "call_url": "#",
        "messages": [{"role": "user", "role_display": "Клиент", "content_lines": ["Привет"], "interrupted": False}],
    },
    "daily_digest.html": {
        "workspace_name": "ООО «Тест»",
        "date_range": "14 августа",
        "total_calls": 1,
        "total_duration": "1 мин",
        "avg_duration": "1 мин",
        "sentiment_positive": 1,
        "sentiment_neutral": 0,
        "sentiment_negative": 0,
        "dashboard_url": "#",
        "calls": [
            {
                "sentiment": "positive",
                "phone_number": "+79991234567",
                "assistant_name": "Алиса",
                "time": "09:00",
                "duration": "1:00",
            }
        ],
    },
    "notification.html": {
        "subject": "Не удалось продлить подписку",
        "body_lines": ["Платёж отклонён банком", "Проверьте способ оплаты"],
        "link": "#",
    },
    "invoice_issued.html": {
        "workspace_name": "Рабочее пространство",
        "customer_entity_name": "ООО «Клиент»",
        "invoice_number": "2026-123",
    },
    "financial_review.html": {
        "review_date": "14 сентября 2026, 06:45 UTC",
        "open_items": 1,
        "sections": [{"title": "Партнёры с незакрытым прошлым месяцем", "total": 1, "rows": ["partner-1"]}],
    },
    "invoice_request.html": {
        "workspace_id": "workspace-1",
        "workspace_name": "Рабочее пространство",
        "customer_entity_name": "ООО «Клиент»",
        "tax_id": "1234567890",
        "contact_email": "accounts@example.com",
        "requester_email": "owner@example.com",
    },
    "contact_form.html": {
        "sender_name": "Анна",
        "sender_email": "anna@example.com",
        "message_lines": ["Хочу подключить ассистента", "Как начать?"],
        "site_domain": "alloya.ru",
    },
    "fraud_alert.html": {
        "call_id": "call-1",
        "workspace_id": "workspace-1",
        "severity": "high",
        "categories": "risk_signal",
        "evidence_lines": ["Цитата из разговора"],
        "call_url": "#",
    },
    "external_deletions.html": {
        "rows": [
            {
                "kind": {"value": "storage_object"},
                "reference": "recordings/call-1.mp3",
                "workspace_id": "workspace-1",
                "attempts": 6,
                "last_error": None,
            }
        ],
    },
}


def child_templates() -> list[Path]:
    return sorted(p for p in TEMPLATE_DIR.glob("*.html") if not p.name.startswith("_"))


def test_the_context_table_covers_every_template():
    assert {p.name for p in child_templates()} == set(CONTEXTS)


@pytest.mark.parametrize("name", sorted(CONTEXTS))
def test_every_template_renders_with_the_brand_frame(name, monkeypatch):
    monkeypatch.setattr(CONFIG, "PUBLIC_BASE_URL", "https://alloya.example/")
    monkeypatch.setattr(CONFIG, "PUBLIC_LEGAL_ENTITY_NAME", "ООО «Отправитель»")
    html = _render(name, CONTEXTS[name])

    assert EMAIL_PALETTE["primary"] in html
    assert "аллоя" in html
    assert "Политика конфиденциальности" in html
    assert ("ООО «Отправитель»" in html) == (name in {"invoice_issued.html", "erasure_confirmation.html"})
    assert 'src="https://alloya.example/apple-touch-icon.png"' in html
    assert 'href="mailto:' + CONFIG.EMAIL_SUPPORT + '"' in html
    assert "border-top:4px" not in html
    assert "Unbounded" not in html and "Onest" not in html
    assert '<html lang="ru"' in html
    assert 'role="presentation"' in html
    card = re.search(r'<table[^>]+class="card"[^>]+>', html).group(0)
    assert "border:1px solid transparent" in card
    for button in re.findall(r'<a class="cta-button"[^>]+>', html):
        assert "border-radius:9999px" in button
    for cell in re.findall(r'<td[^>]+>\s*<a class="cta-button"', html):
        assert "border-radius:9999px" in cell
    if name == "call_details.html":
        assert "Привет" in html


def test_call_sentiment_uses_the_shared_details_table_when_available():
    context = CONTEXTS["call_details.html"]
    for sentiment in (None, "", *SENTIMENT_RU.values()):
        html = _render("call_details.html", {**context, "sentiment_label": sentiment})
        tables = re.findall(r'<table[^>]+class="details"[^>]*>(.*?)</table>', html, re.DOTALL)
        assert len(tables) == 1
        rows = [
            re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
            for row in re.findall(r"<tr>(.*?)</tr>", tables[0], re.DOTALL)
        ]
        expected = [
            ["Ассистент", context["assistant_name"]],
            ["Звонок", context["direction"]],
            ["Собеседник", context["counterparty_number"]],
        ]
        if sentiment:
            expected.append(["Настроение", sentiment])
        assert rows == expected
        assert html.count("Настроение") == bool(sentiment)


@pytest.mark.parametrize("name", sorted(CONTEXTS))
def test_children_extend_the_base_and_hold_no_raw_colors(name):
    source = (TEMPLATE_DIR / name).read_text(encoding="utf-8")

    assert source.startswith('{% extends "_base.html" %}')
    assert re.findall(r"#[0-9a-fA-F]{6}", source) == []


def luminance(color: str) -> float:
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))


def test_body_and_link_text_remain_readable_on_both_canvases():
    for palette in (EMAIL_PALETTE, EMAIL_DARK_PALETTE):
        for text in ("fg", "muted", "primary_strong"):
            for surface in ("bg", "card"):
                light, dark = sorted((luminance(palette[text]), luminance(palette[surface])), reverse=True)
                assert (light + 0.05) / (dark + 0.05) >= 4.5, (palette, text, surface)


def test_rendered_button_label_has_normal_text_contrast():
    html = _render("notification.html", CONTEXTS["notification.html"])
    style = re.search(r'<a class="cta-button"[^>]+style="([^"]+)"', html).group(1)
    properties = dict(declaration.split(":", 1) for declaration in style.split(";") if declaration)
    light, dark = sorted((luminance(properties["color"]), luminance(properties["background"])), reverse=True)
    assert (light + 0.05) / (dark + 0.05) >= 4.5


def test_email_domain_labels_are_exhaustive():
    assert set(WORKSPACE_ROLE_RU) == set(WorkspaceRoleEnum)
    assert set(DIRECTION_RU) == set(CallDirectionEnum)
    assert set(SENTIMENT_RU) == set(SentimentEnum)
