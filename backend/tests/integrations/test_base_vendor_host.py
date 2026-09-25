import pytest

from src.integrations.amocrm.client import AmocrmClient
from src.integrations.base import IntegrationConfigError, vendor_host
from src.integrations.retailcrm.client import RetailcrmClient

VENDOR_TLDS = ("acme.ru", "acme.pro")


def test_a_bare_tenant_name_gets_the_vendor_domain():
    assert vendor_host("tenant", VENDOR_TLDS, "Acme") == ("tenant.acme.ru", "tenant")


def test_a_full_vendor_host_is_accepted_as_pasted():
    assert vendor_host("tenant.acme.pro", VENDOR_TLDS, "Acme") == ("tenant.acme.pro", "tenant")


@pytest.mark.parametrize(
    "pasted",
    [
        "evilacme.ru",
        "acme.ru.attacker.com",
        "169.254.169.254",
        "localhost.attacker.com",
    ],
)
def test_a_host_outside_the_vendor_is_refused(pasted):
    with pytest.raises(IntegrationConfigError):
        vendor_host(pasted, VENDOR_TLDS, "Acme")


def test_an_empty_tenant_is_refused():
    with pytest.raises(IntegrationConfigError):
        vendor_host("   ", VENDOR_TLDS, "Acme")


def test_amocrm_no_longer_dials_an_arbitrary_host():
    with pytest.raises(IntegrationConfigError):
        AmocrmClient(subdomain="internal.attacker.com", access_token="t")


def test_amocrm_still_accepts_what_the_connect_form_asks_for():
    assert AmocrmClient(subdomain="acme", access_token="t").base_url == "https://acme.amocrm.ru/api/v4"
    assert AmocrmClient(subdomain="acme.amocrm.ru", access_token="t").subdomain == "acme"


def test_retailcrm_refuses_a_lookalike_domain():
    with pytest.raises(IntegrationConfigError):
        RetailcrmClient(subdomain="evilretailcrm.ru", api_key="k")


def test_retailcrm_still_accepts_each_supported_domain():
    for host in ("acme.retailcrm.ru", "acme.retailcrm.pro", "acme.retailcrm.es"):
        assert RetailcrmClient(subdomain=host, api_key="k").subdomain == "acme"


@pytest.mark.parametrize(
    "pasted",
    [
        "169.254.169.254#.acme.ru",
        "10.0.0.5/.acme.ru",
        "internal.svc?.acme.ru",
        "127.0.0.1:8443/.acme.ru",
        "kubernetes.default.svc/api/v1/namespaces?.acme.ru",
        "user:pass@evil.tld#.acme.ru",
    ],
)
def test_a_separator_cannot_smuggle_a_foreign_host_past_the_suffix(pasted):
    with pytest.raises(IntegrationConfigError):
        vendor_host(pasted, VENDOR_TLDS, "Acme")


@pytest.mark.parametrize("client, kwargs", [(AmocrmClient, {"access_token": "t"}), (RetailcrmClient, {"api_key": "k"})])
def test_neither_client_can_be_pointed_at_the_metadata_endpoint(client, kwargs):
    vendor = "amocrm.ru" if client is AmocrmClient else "retailcrm.ru"
    with pytest.raises(IntegrationConfigError):
        client(subdomain=f"169.254.169.254#.{vendor}", **kwargs)
