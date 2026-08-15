import ssl
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from src.notifications.max.client import MAX_API_BASE, RUSSIAN_TRUSTED_ROOT_CA, max_ssl_context

PINNED_SHA256 = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"
RENEWAL_NOTICE_DAYS = 90
ROOT_COMMON_NAME = "Russian Trusted Root CA"


def _root() -> x509.Certificate:
    return x509.load_pem_x509_certificate(RUSSIAN_TRUSTED_ROOT_CA.read_bytes())


def test_the_pinned_root_is_the_certificate_we_vetted():
    fingerprint = _root().fingerprint(hashes.SHA256()).hex()

    assert fingerprint == PINNED_SHA256


def test_the_pinned_root_is_the_ministry_root_and_self_signed():
    root = _root()

    assert ROOT_COMMON_NAME in root.subject.rfc4514_string()
    assert root.subject == root.issuer


def test_the_pinned_root_has_not_quietly_expired():
    root = _root()
    now = datetime.now(UTC)

    assert root.not_valid_before_utc <= now
    assert root.not_valid_after_utc > now + timedelta(days=RENEWAL_NOTICE_DAYS)


def test_the_ministry_root_is_trusted_only_by_the_max_client():
    def subjects(context: ssl.SSLContext) -> set[str]:
        return {str(entry.get("subject", "")) for entry in context.get_ca_certs()}

    assert any(ROOT_COMMON_NAME in s for s in subjects(max_ssl_context()))
    assert not any(ROOT_COMMON_NAME in s for s in subjects(ssl.create_default_context()))


def test_the_client_points_at_the_host_that_needs_this_anchor():
    assert MAX_API_BASE == "https://platform-api2.max.ru"


@pytest.mark.parametrize("attempt", [1, 2])
def test_the_context_is_reused_rather_than_rebuilt(attempt):
    assert max_ssl_context() is max_ssl_context()
