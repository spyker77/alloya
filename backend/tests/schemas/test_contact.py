import pytest
from pydantic import ValidationError

from src.schemas.contact import ContactMessageCreate

_VALID_PAYLOAD = {
    "name": "Иван Петров",
    "email": "ivan@example.ru",
    "message": "Здравствуйте! Хочу узнать про тарифы.",
    "pd_consent": True,
}


def test_valid_payload():
    request = ContactMessageCreate(**_VALID_PAYLOAD)
    assert request.name == "Иван Петров"
    assert request.email == "ivan@example.ru"
    assert request.message == "Здравствуйте! Хочу узнать про тарифы."
    # Honeypot + timing stay None when the client omits them.
    assert request.fax_number is None
    assert request.rendered_at_ms is None


def test_honeypot_field_accepted_and_preserved():
    # The schema accepts the honeypot silently — filtering happens in the
    # handler, not the validator, so bots still get a 200 back.
    payload = {**_VALID_PAYLOAD, "fax_number": "https://spam.example.com"}
    request = ContactMessageCreate(**payload)
    assert request.fax_number == "https://spam.example.com"


def test_rendered_at_ms_field_accepted():
    payload = {**_VALID_PAYLOAD, "rendered_at_ms": 1_700_000_000_000}
    request = ContactMessageCreate(**payload)
    assert request.rendered_at_ms == 1_700_000_000_000


def test_rendered_at_ms_rejects_negative():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "rendered_at_ms": -1})


def test_name_required():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "name": ""})


def test_name_max_length():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "name": "x" * 201})


def test_email_must_be_valid():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "email": "not-an-email"})


def test_message_required():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "message": ""})


def test_message_max_length():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "message": "x" * 5001})


def test_fax_number_max_length():
    # Even the honeypot has a cap so a bot can't blow up the payload size.
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "fax_number": "x" * 501})


def test_pd_consent_required():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{k: v for k, v in _VALID_PAYLOAD.items() if k != "pd_consent"})


def test_pd_consent_must_be_granted():
    with pytest.raises(ValidationError):
        ContactMessageCreate(**{**_VALID_PAYLOAD, "pd_consent": False})
