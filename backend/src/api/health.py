import logging

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from src.dependencies import Db

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness_check():
    """Process-alive check for k8s livenessProbe — no dependency checks.
    A DB blip must not restart the pod; only a dead process should.
    """
    return {"status": "ok"}


@router.get("/health")
async def health_check(request: Request, db: Db):
    # Check if application is shutting down (for K8s readiness probe).
    shutdown_event = getattr(request.app.state, "shutdown_event", None)
    if shutdown_event and shutdown_event.is_set():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "shutting_down",
                "accepting_requests": False,
                "message": "Server is shutting down, draining existing connections",
            },
        )

    db_ok = True
    db_error: str | None = None

    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
        db_error = "Database connection failed"
        logger.exception("Health check DB error")

    content = {
        "status": "ok" if db_ok else "degraded",
        "accepting_requests": True,
        "database": {"ok": db_ok, "error": db_error},
    }

    return JSONResponse(
        status_code=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=content,
    )
