import logging

import httpx2
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_random_exponential

logger = logging.getLogger(__name__)

METRICA_UPLOAD_URL = "https://api-metrika.yandex.net/management/v1/counter/{counter_id}/offline_conversions/upload"

METRICA_MAX_RETRIES = 3
METRICA_MIN_WAIT = 1  # seconds
METRICA_MAX_WAIT = 10  # seconds


def _is_retryable(exc: BaseException) -> bool:
    # 429/5xx are transient; other 4xx are deterministic (bad token, bad CSV) — retrying burns time.
    if isinstance(exc, httpx2.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    return isinstance(exc, httpx2.TransportError | OSError)


async def upload_offline_conversions(counter_id: str, token: str, csv_body: str, client_id_type: str) -> bool:
    @retry(
        stop=stop_after_attempt(METRICA_MAX_RETRIES),
        wait=wait_random_exponential(min=METRICA_MIN_WAIT, max=METRICA_MAX_WAIT),
        retry=retry_if_exception(_is_retryable),
        reraise=True,
    )
    async def _upload_with_retry() -> None:
        params = {"client_id_type": client_id_type} if client_id_type else None
        async with httpx2.AsyncClient() as client:
            response = await client.post(
                METRICA_UPLOAD_URL.format(counter_id=counter_id),
                headers={"Authorization": f"OAuth {token}"},
                params=params,
                files={"file": ("conversions.csv", csv_body.encode(), "text/csv")},
                timeout=30,
            )
            response.raise_for_status()

    await _upload_with_retry()
    return True
