import re
from pathlib import Path

import pytest

from src.services.email import EMAIL_PALETTE, _jinja_env

TEMPLATE_DIR = Path(_jinja_env.loader.searchpath[0])

CONTEXTS = {
    "verify_email.html": {"entity_name": "ООО «Тест»", "verify_url": "#", "expires_in_hours": 24, "privacy_url": "#"},
    "password_reset.html": {
        "entity_name": "ООО «Тест»",
        "reset_url": "#",
        "expires_in_minutes": 30,
        "privacy_url": "#",
    },
    "invitation.html": {
        "entity_name": "ООО «Тест»",
        "workspace_name": "ООО «Тест»",
        "inviter_name": "Иван",
        "role": "Администратор",
        "expires_at": "20 августа 2026",
        "invite_url": "#",
        "invite_code": "CODE",
        "max_uses": 3,
        "privacy_url": "#",
    },
    "erasure_confirmation.html": {
        "entity_name": "ООО «Тест»",
        "workspace_name": "ООО «Тест»",
        "phone_number": "+79991234567",
        "erasure_date": "14 августа 2026",
        "requested_by": "a@b.ru",
        "calls_deleted": 1,
        "recordings_deleted": 1,
        "recordings_deferred": 1,
        "campaigns_scrubbed": 0,
        "privacy_url": "#",
    },
    "call_details.html": {
        "entity_name": "ООО «Тест»",
        "assistant_name": "Алиса",
        "call_date": "14 августа",
        "counterparty_number": "+79991234567",
        "direction": "Входящий",
        "duration": "1 мин",
        "sentiment_class": "positive",
        "sentiment_label": "Позитивное",
        "summary": "Итог.",
        "recording_url": "#",
        "privacy_url": "#",
        "messages": [{"role": "user", "role_display": "Клиент", "content": "Привет"}],
    },
    "daily_digest.html": {
        "entity_name": "ООО «Тест»",
        "date_range": "14 августа",
        "total_calls": 1,
        "total_duration": "1 мин",
        "avg_duration": "1 мин",
        "success_rate": 100,
        "sentiment_positive": 1,
        "sentiment_neutral": 0,
        "sentiment_negative": 0,
        "dashboard_url": "#",
        "privacy_url": "#",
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
}


def child_templates() -> list[Path]:
    return sorted(p for p in TEMPLATE_DIR.glob("*.html") if not p.name.startswith("_"))


def test_the_context_table_covers_every_template():
    assert {p.name for p in child_templates()} == set(CONTEXTS)


@pytest.mark.parametrize("name", sorted(CONTEXTS))
def test_every_template_renders_with_the_brand_frame(name):
    html = _jinja_env.get_template(name).render(**CONTEXTS[name])

    assert EMAIL_PALETTE["primary"] in html
    assert "аллоя" in html
    assert "Политика конфиденциальности" in html
    assert "ООО «Тест»" in html


@pytest.mark.parametrize("name", sorted(CONTEXTS))
def test_children_extend_the_base_and_hold_no_raw_colors(name):
    source = (TEMPLATE_DIR / name).read_text(encoding="utf-8")

    assert source.startswith('{% extends "_base.html" %}')
    assert re.findall(r"#[0-9a-fA-F]{6}", source) == []


def test_the_palette_is_the_token_derived_set():
    assert EMAIL_PALETTE == {
        "fg": "#0C0A0C",
        "bg": "#FCFBFC",
        "card": "#ffffff",
        "muted": "#615B61",
        "border": "#E3E0E3",
        "primary": "#D83CE3",
        "accent": "#4158FA",
        "success": "#09D895",
        "success_text": "#00703C",
        "success_tint": "#D3F8EC",
        "warning": "#FD9F07",
        "warning_text": "#824800",
        "warning_tint": "#FFEED2",
        "error": "#E00655",
        "error_text": "#A7003B",
        "error_tint": "#F9D2E0",
        "neutral_tint": "#EEEDEE",
        "neutral_text": "#615B61",
    }
