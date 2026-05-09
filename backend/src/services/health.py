import asyncio
import logging
from collections.abc import Awaitable, Callable

from fastapi import Depends
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.infrastructure.db import get_db
from src.infrastructure.qdrant import get_qdrant_client
from src.infrastructure.redis import get_redis
from src.infrastructure.storage import get_storage
from src.schemas.health import CheckResult, HealthResponse

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECONDS = 2.0  # bounded so a hung dep can't outlast the K8s readiness probe timeout (3s)


class HealthService:
    def __init__(self, db: AsyncSession, redis: Redis):
        self.db = db
        self.redis = redis

    async def _run(self, factory: Callable[[], Awaitable[object]], label: str) -> bool:
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
                await factory()
            return True
        except TimeoutError:
            logger.warning(f"Health check {label} timed out after {CHECK_TIMEOUT_SECONDS:.1f}s")
            return False
        except Exception:
            logger.exception(f"Health check {label} failed")
            return False

    async def check_database(self) -> bool:
        return await self._run(lambda: self.db.execute(text("SELECT 1")), "database")

    async def check_redis(self) -> bool:
        return await self._run(self.redis.ping, "redis")

    async def check_qdrant(self) -> bool:
        client = get_qdrant_client()
        return await self._run(lambda: client.get_collections(), "qdrant")

    async def check_storage(self) -> bool:
        async def _head() -> None:
            async with get_storage() as storage:
                await storage.head_bucket(Bucket=CONFIG.STORAGE_BUCKET)

        return await self._run(_head, "storage")

    async def snapshot(self) -> HealthResponse:
        db_ok, redis_ok, qdrant_ok, storage_ok = await asyncio.gather(
            self.check_database(),
            self.check_redis(),
            self.check_qdrant(),
            self.check_storage(),
        )

        # Postgres + Redis gate readiness (broker piggybacks on Redis).
        # Qdrant + storage are degrade-only — failures don't take the pod out of rotation.
        gating_ok = db_ok and redis_ok
        degraders_ok = qdrant_ok and storage_ok

        if not gating_ok:
            status: str = "unhealthy"
        elif not degraders_ok:
            status = "degraded"
        else:
            status = "ok"

        return HealthResponse(
            status=status,  # type: ignore[arg-type]
            accepting_requests=gating_ok,
            checks={
                "database": CheckResult(ok=db_ok, gating=True),
                "redis": CheckResult(ok=redis_ok, gating=True),
                "qdrant": CheckResult(ok=qdrant_ok, gating=False),
                "storage": CheckResult(ok=storage_ok, gating=False),
            },
        )


async def get_health_service(db: AsyncSession = Depends(get_db), redis: Redis = Depends(get_redis)) -> HealthService:
    return HealthService(db, redis)
