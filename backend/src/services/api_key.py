import hashlib
import logging
import secrets
from datetime import timedelta
from uuid import UUID

import orjson
from fastapi import Depends
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import get_db
from src.infrastructure.redis import get_redis
from src.models.api_key import APIKey
from src.utils.db_utils import paginate
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

LAST_USED_THROTTLE = timedelta(minutes=1)

API_KEY_CACHE_TTL = 300
API_KEY_CACHE_PREFIX = "api_key:"


class APIKeyService:
    def __init__(self, db: AsyncSession, redis: Redis):
        self.db = db
        self.redis = redis

    @staticmethod
    def generate_api_key() -> str:
        return secrets.token_urlsafe(32)

    @staticmethod
    def hash_key(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    @staticmethod
    def get_prefix(key: str) -> str:
        return key[:8]

    async def create_api_key(
        self,
        workspace_id: UUID,
        name: str,
        created_by_user_id: UUID,
        expires_in_days: int | None = None,
        role: WorkspaceRoleEnum = WorkspaceRoleEnum.MEMBER,
    ) -> tuple[APIKey, str]:
        plain_key = self.generate_api_key()
        key_hash = self.hash_key(plain_key)
        key_prefix = self.get_prefix(plain_key)
        expires_at = utcnow() + timedelta(days=expires_in_days) if expires_in_days else None

        api_key = APIKey(
            key_hash=key_hash,
            key_prefix=key_prefix,
            name=name,
            role=role,
            workspace_id=workspace_id,
            created_by_user_id=created_by_user_id,
            expires_at=expires_at,
        )
        self.db.add(api_key)
        await self.db.commit()

        logger.info(f"Created API key {api_key.id} ({key_prefix}...) for workspace {workspace_id}")
        return api_key, plain_key

    async def get_api_key_by_id(self, key_id: UUID, workspace_id: UUID) -> APIKey | None:
        result = await self.db.execute(
            select(APIKey).where(
                APIKey.id == key_id,
                APIKey.workspace_id == workspace_id,
                APIKey.is_active,
            )
        )
        return result.scalar_one_or_none()

    async def validate_api_key(self, plain_key: str) -> APIKey | None:
        key_hash = self.hash_key(plain_key)
        cache_key = f"{API_KEY_CACHE_PREFIX}{key_hash}"

        try:
            cached_data = await self.redis.get(cache_key)
        except RedisError:
            logger.warning("API-key cache read failed — falling back to DB")
            cached_data = None

        if cached_data:
            data = orjson.loads(cached_data)
            result = await self.db.execute(
                select(APIKey).where(
                    APIKey.id == UUID(data["id"]),
                    APIKey.key_hash == key_hash,
                    APIKey.is_active,
                    or_(APIKey.expires_at.is_(None), APIKey.expires_at > utcnow()),
                )
            )
            api_key = result.scalar_one_or_none()
            if api_key:
                await self._update_last_used(api_key)
                return api_key

        result = await self.db.execute(select(APIKey).where(APIKey.key_hash == key_hash, APIKey.is_active))
        api_key = result.scalar_one_or_none()

        if not api_key:
            return None

        if api_key.expires_at and api_key.expires_at <= utcnow():
            api_key.is_active = False
            await self.db.commit()
            logger.info(f"API key {api_key.id} expired and deactivated")
            return None

        try:
            await self.redis.set(
                cache_key,
                orjson.dumps({"id": str(api_key.id), "workspace_id": str(api_key.workspace_id)}),
                ex=API_KEY_CACHE_TTL,
            )
        except RedisError:
            logger.warning("API-key cache write failed — best-effort, skipping")

        await self._update_last_used(api_key)

        return api_key

    async def _update_last_used(self, api_key: APIKey) -> None:
        now = utcnow()
        if api_key.last_used_at is not None and now - api_key.last_used_at < LAST_USED_THROTTLE:
            return
        api_key.last_used_at = now
        await self.db.commit()

    async def list_api_keys(self, workspace_id: UUID, page: int, page_size: int) -> tuple[list[APIKey], int]:
        query = (
            select(APIKey)
            .where(APIKey.workspace_id == workspace_id, APIKey.is_active)
            .order_by(APIKey.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def rotate_api_key(self, key_id: UUID, workspace_id: UUID) -> tuple[APIKey, str] | None:
        api_key = await self.get_api_key_by_id(key_id, workspace_id)
        if not api_key:
            return None

        previous_hash = api_key.key_hash

        plain_key = self.generate_api_key()
        api_key.key_hash = self.hash_key(plain_key)
        api_key.key_prefix = self.get_prefix(plain_key)
        api_key.rotated_at = utcnow()

        await self.db.commit()
        await self._invalidate_cache(previous_hash)

        logger.info(f"Rotated API key {api_key.id}")
        return api_key, plain_key

    async def deactivate_api_key(self, key_id: UUID, workspace_id: UUID) -> bool:
        api_key = await self.get_api_key_by_id(key_id, workspace_id)
        if not api_key:
            return False

        api_key.is_active = False
        await self.db.commit()
        await self._invalidate_cache(api_key.key_hash)

        logger.info(f"Deactivated API key {api_key.id}")
        return True

    async def _invalidate_cache(self, key_hash: str) -> None:
        cache_key = f"{API_KEY_CACHE_PREFIX}{key_hash}"
        try:
            await self.redis.delete(cache_key)
        except RedisError:
            logger.warning("API-key cache invalidation failed — database state remains authoritative")


async def get_api_key_service(db: AsyncSession = Depends(get_db), redis: Redis = Depends(get_redis)) -> APIKeyService:
    return APIKeyService(db, redis)
