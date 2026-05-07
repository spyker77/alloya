import logging

import pytest

from src.logging_config import RedactSensitiveQueryParamsFilter, _redact_query


def test_redact_query_strips_sensitive_values():
    redacted = _redact_query("/install/callback?salon_id=42&user_data=eyJp&user_data_sign=abc")
    assert "salon_id=42" in redacted
    assert "user_data=***" in redacted
    assert "user_data_sign=***" in redacted
    assert "eyJp" not in redacted
    assert "abc" not in redacted


def test_redact_query_passthrough_when_no_query_string():
    assert _redact_query("/api/calls") == "/api/calls"


def test_redact_query_passthrough_when_only_safe_params():
    redacted = _redact_query("/api/calls?limit=50&offset=0")
    assert "limit=50" in redacted
    assert "offset=0" in redacted


def test_redact_query_handles_url_encoded_values():
    # Standard base64 encoding contains '+' and '=' which get URL-encoded as %2B / %3D.
    redacted = _redact_query("/cb?user_data=YWJj%2BdGVzdA%3D%3D&salon_id=1")
    assert "user_data=***" in redacted
    assert "YWJj" not in redacted
    assert "salon_id=1" in redacted


@pytest.mark.parametrize("param", ["token", "password", "api_key", "secret", "auth"])
def test_redact_query_covers_other_sensitive_params(param):
    redacted = _redact_query(f"/some/path?{param}=topsecret")
    assert f"{param}=***" in redacted
    assert "topsecret" not in redacted


def test_filter_rewrites_record_args():
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1", "GET", "/install/callback?user_data=eyJp&salon_id=42", "1.1", 201),
        exc_info=None,
    )
    flt = RedactSensitiveQueryParamsFilter()
    assert flt.filter(record) is True
    rendered = record.getMessage()
    assert "user_data=***" in rendered
    assert "eyJp" not in rendered
    assert "salon_id=42" in rendered


def test_filter_passthrough_for_records_without_args():
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="raw message no args",
        args=None,
        exc_info=None,
    )
    flt = RedactSensitiveQueryParamsFilter()
    assert flt.filter(record) is True
    assert record.getMessage() == "raw message no args"
