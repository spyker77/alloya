import logging
from contextlib import asynccontextmanager

from aiobotocore.session import get_session
from botocore.exceptions import ClientError
from tenacity import AsyncRetrying, RetryError, stop_after_attempt, wait_random_exponential
from types_aiobotocore_s3.client import S3Client

from src.config import CONFIG

logger = logging.getLogger(__name__)


@asynccontextmanager
async def get_storage():
    session = get_session()
    async with session.create_client(
        service_name="s3",
        endpoint_url=CONFIG.STORAGE_ENDPOINT,
        aws_access_key_id=CONFIG.STORAGE_ACCESS_KEY,
        aws_secret_access_key=CONFIG.STORAGE_SECRET_KEY,
    ) as client:
        yield client


async def init_storage():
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
                            await _set_lifecycle_policy(storage, bucket)
                        else:
                            raise
            await _set_encryption_policy(storage, bucket)
        except RetryError:
            logger.exception(f"Failed to initialize storage bucket '{bucket}'")


async def _set_lifecycle_policy(storage: S3Client, bucket: str):
    lifecycle_policy = {
        "Rules": [
            {
                "ID": "DeleteOldRecordings",
                "Filter": {},
                "Status": "Enabled",
                "Expiration": {"Days": CONFIG.STORAGE_RECORDING_EXPIRATION_DAYS},
            }
        ]
    }
    await storage.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration=lifecycle_policy)
    logger.info(f"Lifecycle policy set for bucket '{bucket}': {CONFIG.STORAGE_RECORDING_EXPIRATION_DAYS} days")


async def _set_encryption_policy(storage: S3Client, bucket: str):
    encryption_config = {
        "Rules": [
            {
                "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                "BucketKeyEnabled": True,
            }
        ]
    }
    try:
        await storage.put_bucket_encryption(Bucket=bucket, ServerSideEncryptionConfiguration=encryption_config)
        logger.info(f"Encryption at rest enabled for bucket '{bucket}' (AES-256)")
    except ClientError:
        logger.warning(f"Could not set encryption policy for bucket '{bucket}' (KMS key may not be configured)")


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


# 10 min bounds leak exposure without breaking slow-network fetches.
# Raising it is a security regression.
PRESIGNED_URL_TTL_SECONDS = 600


async def get_file_url(key: str, expires_in: int = PRESIGNED_URL_TTL_SECONDS) -> str | None:
    async with get_storage() as storage:
        try:
            await storage.head_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key)
        except ClientError as e:
            if e.response["Error"]["Code"] == "404":
                return None
            raise

        url = await storage.generate_presigned_url(
            "get_object",
            Params={"Bucket": CONFIG.STORAGE_BUCKET, "Key": key},
            ExpiresIn=expires_in,
        )

        # Rewrite internal MinIO URL to a relative /storage/ path.
        if url:
            url = url.replace(CONFIG.STORAGE_ENDPOINT, "/storage", 1)

        return url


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


def make_absolute_url(relative_path: str) -> str:
    scheme = "http" if CONFIG.DOMAIN in ("localhost", "localhost:80") else "https"
    return f"{scheme}://{CONFIG.DOMAIN}{relative_path}"
