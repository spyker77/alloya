from datetime import timedelta

import orjson
import pytest

from src.infrastructure.redis import redis_context
from src.services import fx
from src.services.fx import (
    FX_REDIS_KEY,
    FX_RESPONSE_MAX_BYTES,
    _fetch_cbr,
    fetch_usd_rate,
    get_usd_to_rub,
    refresh_usd_rate,
)
from src.utils.time_utils import utcnow

SAMPLE_XML = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<ValCurs Date="09.06.2026" name="Foreign Currency Market">'
    '<Valute ID="R01235"><NumCode>840</NumCode><CharCode>USD</CharCode>'
    "<Nominal>1</Nominal><Name>Доллар США</Name><Value>92,3456</Value></Valute>"
    "</ValCurs>"
).encode()


class _FakeResponse:
    def __init__(self, content: bytes):
        self._content = content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self) -> None:
        pass

    async def aiter_bytes(self, chunk_size: int):
        for start in range(0, len(self._content), chunk_size):
            yield self._content[start : start + chunk_size]


class _FakeClient:
    def __init__(self, content: bytes):
        self._content = content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method: str, url: str) -> _FakeResponse:
        return _FakeResponse(self._content)


def _mock_http(monkeypatch, content: bytes) -> None:
    monkeypatch.setattr(fx.httpx2, "AsyncClient", lambda timeout: _FakeClient(content))


async def _rate(value: float):
    return value


async def _boom():
    raise RuntimeError("source down")


async def _clear_stored_rate():
    async with redis_context() as redis:
        await redis.delete(FX_REDIS_KEY)


async def test_cbr_parses_comma_decimal(monkeypatch):
    _mock_http(monkeypatch, SAMPLE_XML)
    assert await _fetch_cbr() == pytest.approx(92.3456)


async def test_cbr_divides_by_nominal(monkeypatch):
    xml = SAMPLE_XML.replace(b"<Nominal>1</Nominal>", b"<Nominal>10</Nominal>").replace(b"92,3456", b"923,456")
    _mock_http(monkeypatch, xml)
    assert await _fetch_cbr() == pytest.approx(92.3456)


async def test_cbr_rejects_xml_entities(monkeypatch):
    xml = b'<!DOCTYPE ValCurs [<!ENTITY value "92,3456">]><ValCurs><Valute ID="R01235"><Value>&value;</Value></Valute></ValCurs>'
    _mock_http(monkeypatch, xml)

    with pytest.raises(ValueError, match="DTD and entities"):
        await _fetch_cbr()


async def test_fx_source_rejects_oversized_response(monkeypatch):
    _mock_http(monkeypatch, b"x" * (FX_RESPONSE_MAX_BYTES + 1))

    with pytest.raises(ValueError, match="exceeds"):
        await _fetch_cbr()


async def test_cbr_mirror_parse(monkeypatch):
    _mock_http(monkeypatch, orjson.dumps({"Valute": {"USD": {"Value": 92.3456, "Nominal": 1}}}))
    assert await fx._fetch_cbr_mirror() == pytest.approx(92.3456)


async def test_erapi_parse(monkeypatch):
    _mock_http(monkeypatch, orjson.dumps({"rates": {"RUB": 92.3456}}))
    assert await fx._fetch_erapi() == pytest.approx(92.3456)


async def test_failover_to_next_source(monkeypatch):
    monkeypatch.setattr(fx, "_fetch_cbr", _boom)
    monkeypatch.setattr(fx, "_fetch_cbr_mirror", lambda: _rate(93.5))
    rate, source = await fetch_usd_rate()
    assert rate == pytest.approx(93.5)
    assert source == "cbr-mirror"


async def test_insane_rate_skips_to_next_source(monkeypatch):
    monkeypatch.setattr(fx, "_fetch_cbr", lambda: _rate(2.0))  # below sanity floor — not trusted
    monkeypatch.setattr(fx, "_fetch_cbr_mirror", lambda: _rate(93.5))
    rate, source = await fetch_usd_rate()
    assert rate == pytest.approx(93.5)
    assert source == "cbr-mirror"


async def test_all_sources_failed_raises(monkeypatch):
    for name in ("_fetch_cbr", "_fetch_cbr_mirror", "_fetch_erapi"):
        monkeypatch.setattr(fx, name, _boom)
    with pytest.raises(RuntimeError, match="all FX sources failed"):
        await fetch_usd_rate()


async def test_refresh_stores_and_get_returns(monkeypatch):
    await _clear_stored_rate()
    _mock_http(monkeypatch, SAMPLE_XML)
    assert await refresh_usd_rate() == pytest.approx(92.3456)
    assert await get_usd_to_rub() == pytest.approx(92.3456)


async def test_get_uses_stored_rate():
    assert await get_usd_to_rub() == 77.0  # the autouse conftest seed


async def test_get_fetches_live_on_miss(monkeypatch):
    await _clear_stored_rate()
    monkeypatch.setattr(fx, "fetch_usd_rate", lambda: _rate((94.2, "cbr")))
    assert await get_usd_to_rub() == pytest.approx(94.2)


async def test_get_returns_stale_rate_with_alert(caplog):
    # Last-known beats a live re-fetch mid-request — but it must scream in logs.
    payload = orjson.dumps({"rate": 95.5, "fetched_at": (utcnow() - timedelta(days=3)).isoformat()})
    async with redis_context() as redis:
        await redis.set(FX_REDIS_KEY, payload)
    with caplog.at_level("ERROR"):
        assert await get_usd_to_rub() == pytest.approx(95.5)
    assert any("stale" in r.message for r in caplog.records)
    async with redis_context() as redis:
        await redis.delete(FX_REDIS_KEY)


async def test_get_survives_redis_failure_via_live_fetch(monkeypatch):
    def _broken_redis():
        raise RuntimeError("redis down")

    monkeypatch.setattr(fx, "redis_context", _broken_redis)
    monkeypatch.setattr(fx, "fetch_usd_rate", lambda: _rate((96.1, "cbr")))
    assert await get_usd_to_rub() == pytest.approx(96.1)


async def test_get_raises_when_nothing_available(monkeypatch):
    await _clear_stored_rate()
    for name in ("_fetch_cbr", "_fetch_cbr_mirror", "_fetch_erapi"):
        monkeypatch.setattr(fx, name, _boom)
    with pytest.raises(RuntimeError):
        await get_usd_to_rub()
