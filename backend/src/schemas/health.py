from typing import Literal

from pydantic import BaseModel

HealthStatus = Literal["ok", "degraded", "unhealthy", "shutting_down"]


class CheckResult(BaseModel):
    ok: bool
    gating: bool


class HealthResponse(BaseModel):
    status: HealthStatus
    accepting_requests: bool
    checks: dict[str, CheckResult] | None = None
