from pydantic import BaseModel

from src.enums.common import HealthStatusEnum


class CheckResult(BaseModel):
    ok: bool
    gating: bool


class HealthResponse(BaseModel):
    status: HealthStatusEnum
    accepting_requests: bool
    checks: dict[str, CheckResult] | None = None
