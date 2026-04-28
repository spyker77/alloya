import logging
from typing import Any

import httpx
import orjson

from src.config import CONFIG
from src.infrastructure.numbers.voximplant_api import VoximplantApi

logger = logging.getLogger(__name__)


class VoximplantCallManager:
    def __init__(self, *, http_client: httpx.AsyncClient) -> None:
        self._api = VoximplantApi(http_client)

    async def start_outbound_call(
        self,
        *,
        rule_id: str,
        called_number: str,
        outgoing_number: str,
        call_id: str,
        ws_url: str,
    ) -> dict[str, Any]:
        # VoxEngine receives ``script_custom_data`` and dials ``called_number``
        # from ``outgoing_number``, then opens a WS to ``ws_url`` for
        # bidirectional audio. Non-idempotent: a retry would launch a 2nd
        # scenario.
        custom_data = orjson.dumps(
            {
                "call_id": call_id,
                "called_number": called_number,
                "outgoing_number": outgoing_number,
                "ws_url": ws_url,
            }
        ).decode()
        result = await self._api.post_non_idempotent(
            "StartScenarios",
            {
                "rule_id": rule_id or CONFIG.VOXIMPLANT_RULE_ID,
                "script_custom_data": custom_data,
            },
        )
        logger.info("Voximplant StartScenarios for call %s OK", call_id)
        return result

    async def get_call_history(self, call_session_history_id: str) -> dict[str, Any] | None:
        # Returns the matching ``result[0]`` record (which carries ``cost`` in
        # account-currency major units, typically RUB) or ``None`` when no
        # record can be found. Idempotent.
        response = await self._api.post_idempotent(
            "GetCallHistory",
            {"call_session_history_id": call_session_history_id},
        )
        records = response.get("result") or []
        return records[0] if records else None
