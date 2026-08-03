import logging
from typing import Any

import httpx2

from src.config import CONFIG
from src.enums.billing import LegalFormEnum
from src.infrastructure.payments.base import retry_transient
from src.schemas.workspace import LegalEntityLookupResponse

logger = logging.getLogger(__name__)

DADATA_FINDBYID_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
HTTP_TIMEOUT = 8.0


# DaData is RU-only, so every resolved form is a RU_* one.
# https://www.consultant.ru/document/cons_doc_LAW_124770/
OPF_PREFIX_TO_LEGAL_FORM: dict[str, LegalFormEnum] = {
    "1 23": LegalFormEnum.RU_LLC,
    "12300": LegalFormEnum.RU_LLC,
    "12200": LegalFormEnum.RU_JSC,
    "12247": LegalFormEnum.RU_JSC,
    "12267": LegalFormEnum.RU_JSC,
    "50102": LegalFormEnum.RU_IP,
    "50101": LegalFormEnum.RU_IP,
    "70400": LegalFormEnum.RU_NONPROFIT,
    "20100": LegalFormEnum.RU_NONPROFIT,
    "20300": LegalFormEnum.RU_NONPROFIT,
}


def _resolve_legal_form(opf_code: str | None, opf_short: str | None) -> LegalFormEnum | None:
    if opf_code:
        for prefix, form in OPF_PREFIX_TO_LEGAL_FORM.items():
            if opf_code.startswith(prefix.replace(" ", "")):
                return form
    if opf_short:
        upper = opf_short.upper().strip()
        if upper.startswith("ООО"):
            return LegalFormEnum.RU_LLC
        if upper.startswith("АО") or upper.startswith("ПАО") or upper.startswith("НАО"):
            return LegalFormEnum.RU_JSC
        if upper.startswith("ИП"):
            return LegalFormEnum.RU_IP
        if upper in ("НКО", "АНО", "ФОНД"):
            return LegalFormEnum.RU_NONPROFIT
    return None


@retry_transient
async def _post(payload: dict[str, Any]) -> dict[str, Any]:
    headers = {
        "Authorization": f"Token {CONFIG.DADATA_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        resp = await client.post(DADATA_FINDBYID_URL, json=payload, headers=headers)
        resp.raise_for_status()
        return resp.json()


async def lookup_by_inn(inn: str) -> LegalEntityLookupResponse | None:
    if not CONFIG.DADATA_API_KEY:
        logger.info("DaData lookup skipped — DADATA_API_KEY not configured")
        return None

    try:
        result = await _post({"query": inn, "count": 1})
    except httpx2.HTTPError as e:
        logger.warning(f"DaData lookup transport error for inn={inn}: {e}")
        return None

    suggestions = result.get("suggestions") or []
    if not suggestions:
        return LegalEntityLookupResponse(found=False)

    data = suggestions[0].get("data") or {}
    name = data.get("name") or {}
    address = data.get("address") or {}
    state = data.get("state") or {}
    opf = data.get("opf") or {}

    return LegalEntityLookupResponse(
        found=True,
        legal_form=_resolve_legal_form(opf.get("code"), opf.get("short")),
        entity_name=name.get("short_with_opf") or name.get("full_with_opf"),
        tax_id=data.get("inn"),
        kpp=data.get("kpp"),
        ogrn=data.get("ogrn"),
        legal_address=address.get("unrestricted_value") or address.get("value"),
        state_status=state.get("status"),
    )
