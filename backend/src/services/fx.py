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

# Refuse to store obviously broken parses — a wrong FX rate silently corrupts all COGS records.
RATE_SANITY_RANGE = (20.0, 1000.0)


async def _fetch_cbr() -> float:
    async with httpx2.AsyncClient(timeout=15) as client:
        response = await client.get(CBR_DAILY_URL)
        response.raise_for_status()
    root = ET.fromstring(response.content)
    valute = root.find(f"./Valute[@ID='{USD_VALUTE_ID}']")
    if valute is None:
        raise ValueError("USD valute not found in CBR response")
    value = float(valute.findtext("Value", "").replace(",", "."))
    nominal = int(valute.findtext("Nominal", "1"))
    return value / nominal


async def _fetch_cbr_mirror() -> float:
    async with httpx2.AsyncClient(timeout=15) as client:
        response = await client.get(CBR_MIRROR_URL)
        response.raise_for_status()
    usd = orjson.loads(response.content)["Valute"]["USD"]
    return float(usd["Value"]) / int(usd.get("Nominal", 1))


async def _fetch_erapi() -> float:
    async with httpx2.AsyncClient(timeout=15) as client:
        response = await client.get(ERAPI_URL)
        response.raise_for_status()
    return float(orjson.loads(response.content)["rates"]["RUB"])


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
