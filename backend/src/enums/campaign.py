from enum import StrEnum


class ScheduleTypeEnum(StrEnum):
    IMMEDIATE = "immediate"
    SCHEDULED = "scheduled"
    RECURRING = "recurring"


class CampaignStatusEnum(StrEnum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    STOPPED = "stopped"


class CallPurposeEnum(StrEnum):
    INFORMING = "informing"
    SERVICE = "service"
    SALES = "sales"


SELF_SERVE_CALL_PURPOSES = (CallPurposeEnum.INFORMING, CallPurposeEnum.SERVICE)
