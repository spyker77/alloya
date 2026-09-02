import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

import httpx2
import orjson

from src.infrastructure.redis import redis_context
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

CBR_DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
CBR_MIRROR_URL = "https://www.cbr-xml-daily.ru/daily_json.js"
ERAPI_URL = "https://open.er-api.com/v6/latest/USD"
USD_VALUTE_ID = "R01235"
FX_REDIS_KEY = "fx:usd_rub"
FX_STALE_AFTER = timedelta(hours=48)
FX_RESPONSE_MAX_BYTES = 64 * 1024

# Refuse to store obviously broken parses — a wrong FX rate silently corrupts all COGS records.
RATE_SANITY_RANGE = (20.0, 1000.0)


async def _fetch_body(url: str) -> bytes:
    chunks = []
    size = 0
    async with httpx2.AsyncClient(timeout=15) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(chunk_size=FX_RESPONSE_MAX_BYTES):
            size += len(chunk)
            if size > FX_RESPONSE_MAX_BYTES:
                raise ValueError(f"FX response exceeds {FX_RESPONSE_MAX_BYTES} bytes")
            chunks.append(chunk)
    return b"".join(chunks)


async def _fetch_cbr() -> float:
    content = await _fetch_body(CBR_DAILY_URL)
    normalized = content.upper()
    if b"\x00" in content or b"<!DOCTYPE" in normalized or b"<!ENTITY" in normalized:
        raise ValueError("DTD and entities are not allowed in CBR response")
    root = ET.fromstring(content)
    if root.tag != "ValCurs":
        raise ValueError("Unexpected CBR document root")
    valute = root.find(f"./Valute[@ID='{USD_VALUTE_ID}']")
    if valute is None:
        raise ValueError("USD valute not found in CBR response")
    value = float(valute.findtext("Value", "").replace(",", "."))
    nominal = int(valute.findtext("Nominal", "1"))
    return value / nominal


async def _fetch_cbr_mirror() -> float:
    usd = orjson.loads(await _fetch_body(CBR_MIRROR_URL))["Valute"]["USD"]
    return float(usd["Value"]) / int(usd.get("Nominal", 1))


async def _fetch_erapi() -> float:
    return float(orjson.loads(await _fetch_body(ERAPI_URL))["rates"]["RUB"])


async def fetch_usd_rate() -> tuple[float, str]:
    """First sane rate from: ЦБ (official) → ЦБ mirror → er-api. Raises only when every source fails."""
    for name, fetch in (("cbr", _fetch_cbr), ("cbr-mirror", _fetch_cbr_mirror), ("er-api", _fetch_erapi)):
        try:
            rate = await fetch()
        except Exception as e:
            logger.warning(f"FX source {name} failed: {e}")
            continue
        if RATE_SANITY_RANGE[0] <= rate <= RATE_SANITY_RANGE[1]:
            return rate, name
        logger.warning(f"FX source {name} returned rate {rate} outside sanity range {RATE_SANITY_RANGE}")
    raise RuntimeError("all FX sources failed")


async def refresh_usd_rate() -> float:
    """Fetch and persist the rate. No TTL — the last known rate survives until replaced."""
    rate, source = await fetch_usd_rate()
    payload = orjson.dumps({"rate": rate, "source": source, "fetched_at": utcnow().isoformat()})
    try:
        async with redis_context() as redis:
            await redis.set(FX_REDIS_KEY, payload)
    except Exception:
        logger.exception("FX rate fetched but could not be stored; serving it uncached")
    logger.info(f"USD→RUB rate refreshed: {rate} (source: {source})")
    return rate


async def get_usd_to_rub() -> float:
    """Stored rate, else live multi-source fetch; raises only when nothing is available — callers skip the event."""
    try:
        async with redis_context() as redis:
            raw = await redis.get(FX_REDIS_KEY)
        if raw is not None:
            data = orjson.loads(raw)
            fetched_at = data.get("fetched_at")
            if fetched_at and utcnow() - datetime.fromisoformat(fetched_at) > FX_STALE_AFTER:
                logger.error(f"Stored FX rate is stale (fetched_at={fetched_at}) — check refresh_usd_rate_task")
            return float(data["rate"])
    except Exception:
        logger.exception("FX rate lookup failed; falling through to a live fetch")
    try:
        return await refresh_usd_rate()
    except Exception:
        logger.critical("FX rate unavailable: no stored rate and all sources failed")
        raise
