import argparse
from datetime import UTC, datetime

import pytest
from tests.manual import check_telephony_qa as qa
from tests.manual.check_telephony_qa import (
    UNDER_TEST,
    _caller,
    _deployed_base_url,
    _e164,
    _positive_rounds,
    _run_failed,
)

from src.enums.assistant import YandexVoiceEnum


def test_paid_qa_uses_deployed_yandex_voices():
    deployed = {voice.value for voice in YandexVoiceEnum}

    assert UNDER_TEST["voice"] in deployed
    assert _caller("test")["voice"] in deployed


@pytest.mark.parametrize("url", ["http://localhost:8000", "https://127.0.0.1", "http://alloya.ru"])
def test_paid_qa_refuses_an_api_without_the_deployed_https_media_edge(url):
    with pytest.raises(argparse.ArgumentTypeError):
        _deployed_base_url(url)


def test_paid_qa_normalizes_a_deployed_url():
    assert _deployed_base_url(" https://alloya.ru/ ") == "https://alloya.ru"


@pytest.mark.parametrize("number", ["80001234567", "+7 000 123-45-67", "+0", ""])
def test_paid_qa_refuses_non_e164_numbers(number):
    with pytest.raises(argparse.ArgumentTypeError):
        _e164(number)


def test_paid_qa_requires_at_least_one_round():
    with pytest.raises(argparse.ArgumentTypeError):
        _positive_rounds("0")


def test_paid_qa_gate_fails_closed_on_failed_or_indeterminate_scenarios_and_restore_errors():
    assert _run_failed([{"passed": True}], restore_failed=False) is False
    assert _run_failed([{"passed": False}], restore_failed=False) is True
    assert _run_failed([{"passed": None}], restore_failed=False) is True
    assert _run_failed([{"passed": True}], restore_failed=True) is True


def test_paid_qa_matches_both_legs_of_the_owned_did_pair(monkeypatch):
    dialled_at = datetime(2026, 9, 1, tzinfo=UTC)
    calls = [
        {
            "id": "unrelated",
            "direction": "incoming",
            "called_number": "+70000000002",
            "outgoing_number": "+70000000009",
            "created_at": dialled_at.isoformat(),
        },
        {
            "id": "qa-leg",
            "direction": "incoming",
            "called_number": "+70000000002",
            "outgoing_number": "+70000000001",
            "created_at": dialled_at.isoformat(),
        },
    ]

    class _Response:
        @staticmethod
        def json():
            return {"items": calls}

    monkeypatch.setattr(qa.httpx2, "get", lambda *args, **kwargs: _Response())

    found = qa._find_inbound_leg("https://alloya.ru", {}, "+70000000002", "+70000000001", dialled_at)

    assert found is not None
    assert found["id"] == "qa-leg"
