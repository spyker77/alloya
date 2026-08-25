import logging

import orjson

from src.config import CONFIG
from src.enums.telephony import CallSignatureStatusEnum, CallSignatureTypeEnum
from src.infrastructure.numbers.exolve_branded_call import CallSignature
from src.infrastructure.numbers.factory import get_branded_call_api
from src.infrastructure.redis import redis_context
from src.utils.time_utils import from_iso

logger = logging.getLogger(__name__)

PLATFORM_SIGNATURE_CACHE_KEY_PREFIX = "phone:call_signature"
PLATFORM_SIGNATURE_TTL_SECONDS = 3600


async def get_platform_call_signature(country_code: str) -> CallSignature | None:
    if not CONFIG.CALL_SIGNATURE_ENABLED:
        return None
    api = get_branded_call_api(country_code)
    if api is None:
        return None
    cached = await _cache_load(country_code)
    if cached is not None:
        return cached
    try:
        signatures = await api.list_signatures()
    except Exception as e:
        logger.warning(f"Call signature lookup failed ({e}); the numbers page will omit it")
        return None
    signature = pick_display_signature(signatures)
    if signature is not None:
        await _cache_store(country_code, signature)
    return signature


def pick_display_signature(signatures: list[CallSignature]) -> CallSignature | None:
    if not signatures:
        return None
    return sorted(
        signatures,
        key=lambda s: (
            s.status == CallSignatureStatusEnum.ACTIVE,
            s.type == CallSignatureTypeEnum.EXTENDED,
        ),
        reverse=True,
    )[0]


def _cache_key(country_code: str) -> str:
    return f"{PLATFORM_SIGNATURE_CACHE_KEY_PREFIX}:{country_code.upper()}"


async def _cache_load(country_code: str) -> CallSignature | None:
    try:
        async with redis_context() as redis:
            raw = await redis.get(_cache_key(country_code))
    except Exception as e:
        logger.warning(f"Call signature cache read failed ({e}); falling back to upstream")
        return None
    if raw is None:
        return None
    try:
        data = orjson.loads(raw)
        return CallSignature(
            resource_id=data["resource_id"],
            label=data["label"],
            type=CallSignatureTypeEnum(data["type"]),
            status=CallSignatureStatusEnum(data["status"]),
            mass_authorized=data["mass_authorized"],
            activated_at=from_iso(data["activated_at"]) if data.get("activated_at") else None,
        )
    except Exception as e:
        logger.warning(f"Call signature cache decode failed ({e}); refetching")
        return None


async def _cache_store(country_code: str, signature: CallSignature) -> None:
    payload = {
        "resource_id": signature.resource_id,
        "label": signature.label,
        "type": signature.type.value,
        "status": signature.status.value,
        "mass_authorized": signature.mass_authorized,
        "activated_at": signature.activated_at.isoformat() if signature.activated_at else None,
    }
    try:
        async with redis_context() as redis:
            await redis.set(_cache_key(country_code), orjson.dumps(payload), ex=PLATFORM_SIGNATURE_TTL_SECONDS)
    except Exception as e:
        logger.warning(f"Call signature cache write failed ({e}); continuing without cache")
