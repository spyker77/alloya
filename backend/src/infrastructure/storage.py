import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from aiobotocore.session import get_session
from botocore.exceptions import ClientError
from tenacity import AsyncRetrying, RetryError, stop_after_attempt, wait_random_exponential
from types_aiobotocore_s3.client import S3Client

from src.config import CONFIG

logger = logging.getLogger(__name__)

RECORDING_PREFIX = "recordings/"

_clients: dict[str, S3Client] = {}
_client_stack = AsyncExitStack()
_client_lock = asyncio.Lock()


async def _get_client(endpoint_url: str) -> S3Client:
    client = _clients.get(endpoint_url)
    if client is not None:
        return client
    async with _client_lock:
        if endpoint_url not in _clients:
            _clients[endpoint_url] = await _client_stack.enter_async_context(
                get_session().create_client(
                    service_name="s3",
                    endpoint_url=endpoint_url,
                    aws_access_key_id=CONFIG.STORAGE_ACCESS_KEY,
                    aws_secret_access_key=CONFIG.STORAGE_SECRET_KEY,
                )
            )
        return _clients[endpoint_url]


@asynccontextmanager
async def get_storage(endpoint_url: str | None = None) -> AsyncIterator[S3Client]:
    yield await _get_client(endpoint_url or CONFIG.STORAGE_ENDPOINT)


async def close_storage() -> None:
    global _client_stack
    await _client_stack.aclose()
    _clients.clear()
    _client_stack = AsyncExitStack()


async def init_storage() -> None:
    bucket = CONFIG.STORAGE_BUCKET

    async with get_storage() as storage:
        try:
            async for attempt in AsyncRetrying(stop=stop_after_attempt(5), wait=wait_random_exponential(min=1, max=10)):
                with attempt:
                    try:
                        await storage.head_bucket(Bucket=bucket)
                        logger.info(f"Storage bucket '{bucket}' exists")
                    except ClientError as e:
                        if e.response["Error"]["Code"] == "404":
                            await storage.create_bucket(Bucket=bucket)
                            logger.info(f"Storage bucket '{bucket}' created")
                        else:
                            raise
                    await _set_lifecycle_policy(storage, bucket)
        except RetryError:
            logger.exception(f"Failed to initialize storage bucket '{bucket}'")


async def _set_lifecycle_policy(storage: S3Client, bucket: str):
    lifecycle_policy = {
        "Rules": [
            {
                "ID": "DeleteOldRecordings",
                "Filter": {"Prefix": RECORDING_PREFIX},
                "Status": "Enabled",
                "Expiration": {"Days": CONFIG.RETENTION_CALL_DAYS},
            }
        ]
    }
    await storage.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration=lifecycle_policy)
    logger.info(f"Lifecycle policy set for bucket '{bucket}': {CONFIG.RETENTION_CALL_DAYS} days")


def recording_storage_key(call_id: object) -> str:
    return f"{RECORDING_PREFIX}{call_id}.mp3"


async def save_file(key: str, data: bytes, content_type: str) -> str:
    async with get_storage() as storage:
        await storage.put_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key, Body=data, ContentType=content_type)
        logger.info(f"File saved: {key} ({len(data)} bytes)")
    return key


async def get_file(key: str) -> bytes | None:
    async with get_storage() as storage:
        try:
            response = await storage.get_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key)
            if response and response.get("Body"):
                return await response["Body"].read()
            return None
        except ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                logger.warning(f"File not found: {key}")
                return None
            raise


PRESIGNED_URL_TTL_SECONDS = 600


async def get_file_url(key: str, expires_in: int = PRESIGNED_URL_TTL_SECONDS) -> str | None:
    try:
        async with get_storage() as storage:
            await storage.head_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key)
        async with get_storage(endpoint_url=CONFIG.STORAGE_PUBLIC_ENDPOINT or CONFIG.STORAGE_ENDPOINT) as signer:
            return await signer.generate_presigned_url(
                "get_object",
                Params={"Bucket": CONFIG.STORAGE_BUCKET, "Key": key},
                ExpiresIn=expires_in,
            )
    except ClientError as e:
        if e.response["Error"]["Code"] != "404":
            logger.warning(f"Could not generate presigned URL for {key}: {e}")
        return None
    except Exception as e:
        logger.warning(f"Storage unavailable generating presigned URL for {key}: {e}")
        return None


async def list_files(prefix: str) -> list[str]:
    keys: list[str] = []
    async with get_storage() as storage:
        paginator = storage.get_paginator("list_objects_v2")
        async for page in paginator.paginate(Bucket=CONFIG.STORAGE_BUCKET, Prefix=prefix):
            keys.extend(item["Key"] for item in page.get("Contents", []))
    return keys


async def copy_file(source_key: str, target_key: str) -> None:
    async with get_storage() as storage:
        await storage.copy_object(
            Bucket=CONFIG.STORAGE_BUCKET,
            Key=target_key,
            CopySource={"Bucket": CONFIG.STORAGE_BUCKET, "Key": source_key},
        )


async def delete_file(key: str) -> bool:
    async with get_storage() as storage:
        try:
            await storage.delete_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key)
            logger.info(f"File deleted: {key}")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                return False
            raise
