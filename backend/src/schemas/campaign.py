from datetime import datetime, time
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, computed_field, field_validator

from src.enums.assistant import (
    AgentRoleEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    VadModeEnum,
    YandexAmpluaEnum,
)
from src.enums.assistant import (
    VoiceEnum as VoiceUnion,
)
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import CurrencyEnum, LanguageEnum
from src.security.phone import E164_PATTERN
from src.utils.cron_utils import CronExpression
from src.utils.phone import normalize_to_e164


class CallingHours(BaseModel):
    start: time = time(9, 0)
    end: time = time(18, 0)
    days: list[int] = [1, 2, 3, 4, 5]  # Mon-Fri (ISO 8601: 1=Monday, 7=Sunday)

    @field_validator("days")
    @classmethod
    def validate_days(cls, v: list[int]) -> list[int]:
        if not all(isinstance(d, int) and 1 <= d <= 7 for d in v):
            raise ValueError("Days must be integers 1-7 (Mon-Sun)")
        return sorted(set(v))


# One upload must not become a memory/DoS vector. Mirrored in frontend src/lib/constants.ts — keep in sync.
MAX_CALL_LIST_CONTACTS = 10_000


class CampaignContact(BaseModel):
    phone: str = Field(..., min_length=8, max_length=16, pattern=E164_PATTERN)
    name: str | None = Field(None, description="Contact name")
    variables: dict[str, Any] | None = Field(None, description="Template variables for this contact")

    @field_validator("phone", mode="before")
    @classmethod
    def _normalize_phone(cls, v: Any) -> Any:
        return normalize_to_e164(v) if isinstance(v, str) else v


# A duplicate number in one upload would dial the same person twice — keep the first occurrence.
def _dedupe_by_phone(contacts: list[CampaignContact]) -> list[CampaignContact]:
    seen: set[str] = set()
    unique = []
    for contact in contacts:
        if contact.phone not in seen:
            seen.add(contact.phone)
            unique.append(contact)
    return unique


class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(None, max_length=1000)
    assistant_id: UUID = Field(..., description="Assistant to use for calls")
    schedule_type: ScheduleTypeEnum = Field(
        default=ScheduleTypeEnum.IMMEDIATE,
        description="How to schedule the campaign",
    )
    scheduled_at: AwareDatetime | None = Field(None, description="When to start (for scheduled campaigns)")
    cron_expression: CronExpression = Field(
        None,
        description="Cron expression for recurring campaigns",
    )

    call_list: list[CampaignContact] = Field(
        default_factory=list,
        max_length=MAX_CALL_LIST_CONTACTS,
        description="List of contacts to call",
    )
    calling_hours: CallingHours | None = Field(None, description="When calls can be made")

    @field_validator("call_list")
    @classmethod
    def _dedupe_call_list(cls, v: list[CampaignContact]) -> list[CampaignContact]:
        return _dedupe_by_phone(v)


class CampaignUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    schedule_type: ScheduleTypeEnum | None = None
    scheduled_at: AwareDatetime | None = None
    cron_expression: CronExpression = None

    call_list: list[CampaignContact] | None = Field(None, max_length=MAX_CALL_LIST_CONTACTS)
    calling_hours: CallingHours | None = None

    @field_validator("call_list")
    @classmethod
    def _dedupe_call_list(cls, v: list[CampaignContact] | None) -> list[CampaignContact] | None:
        return _dedupe_by_phone(v) if v is not None else None


class CampaignResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    schedule_type: ScheduleTypeEnum
    scheduled_at: datetime | None
    cron_expression: str | None
    call_list: list[CampaignContact] | None
    calling_hours: CallingHours | None
    status: CampaignStatusEnum
    started_at: datetime | None
    completed_at: datetime | None
    last_call_at: datetime | None
    workspace_id: UUID
    assistant_id: UUID
    created_by_id: UUID | None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def total_contacts(self) -> int:
        return len(self.call_list) if self.call_list else 0


class CampaignListResponse(BaseModel):
    items: list[CampaignResponse]
    total: int
    page: int
    page_size: int


class CampaignStatsResponse(BaseModel):
    total_contacts: int
    completed_calls: int
    successful_calls: int
    failed_calls: int
    pending_calls: int
    success_rate: float
    average_duration: float
    total_cost: int
    currency: CurrencyEnum


class RoleDefinitionResponse(BaseModel):
    role: AgentRoleEnum
    name: str
    description: str
    icon: str
    use_case: str
    default_prompt: str
    default_first_message: str | None
    default_first_message_mode: FirstMessageModeEnum
    default_voice: VoiceUnion
    default_amplua: YandexAmpluaEnum
    default_language: LanguageEnum
    default_enabled_builtin_tools: list[BuiltinToolEnum]
    default_vad_mode: VadModeEnum
    default_silence_timeout_seconds: int
    default_max_duration_seconds: int
    default_auto_retry_enabled: bool
    default_max_retry_attempts: int
    default_retry_delay_minutes: int


class RolesListResponse(BaseModel):
    roles: list[RoleDefinitionResponse]
