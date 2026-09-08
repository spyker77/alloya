import pytest
from pydantic import ValidationError

from src.schemas.attribution import WorkspaceAttribution


@pytest.mark.parametrize("field", ["referrer", "last_referrer"])
@pytest.mark.parametrize(
    ("value", "host"),
    [
        ("https://user:secret@ChatGPT.com:8443/c/private?email=private#fragment", "chatgpt.com"),
        ("yandex.ru", "yandex.ru"),
        ("https://яндекс.рф/search?text=private", "xn--d1acpjx3f.xn--p1ai"),
        ("not a url", None),
        ("javascript:alert(1)", None),
        ("file:///private", None),
        ("", None),
        (None, None),
    ],
)
def test_referrers_store_only_http_hosts(field, value, host):
    result = WorkspaceAttribution.model_validate({field: value})
    assert getattr(result, field) == host


@pytest.mark.parametrize("field", ["landing_page", "last_landing_page"])
@pytest.mark.parametrize(
    ("value", "path"),
    [
        ("/pricing?email=private#secret", "/pricing"),
        ("/platform#private", "/platform"),
        ("/" + "a" * 2000, "/" + "a" * 1023),
        ("https://alloya.ru/private?token=secret", None),
        ("//private.example/path", None),
        ("javascript:alert(1)", None),
        (None, None),
    ],
)
def test_landing_pages_store_only_bounded_paths(field, value, path):
    result = WorkspaceAttribution.model_validate({field: value})
    assert getattr(result, field) == path


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("yclid", 64),
        ("last_yclid", 64),
        ("last_paid_yclid", 64),
        ("gclid", 128),
        ("last_gclid", 128),
        ("last_paid_gclid", 128),
    ],
)
def test_paid_click_ids_remain_bounded(field, limit):
    assert getattr(WorkspaceAttribution.model_validate({field: "x" * limit}), field) == "x" * limit
    with pytest.raises(ValidationError):
        WorkspaceAttribution.model_validate({field: "x" * (limit + 1)})
