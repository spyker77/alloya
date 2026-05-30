from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TeamMemberRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    voice: str
    avatar_url: str | None


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(None, max_length=2000)
    member_ids: list[UUID] = Field(default_factory=list)
    entry_assistant_id: UUID | None = None


class TeamUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, max_length=2000)
    member_ids: list[UUID] | None = None
    entry_assistant_id: UUID | None = None


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    entry_assistant_id: UUID | None
    members: list[TeamMemberRef]
    created_at: datetime
    updated_at: datetime


class TeamListResponse(BaseModel):
    items: list[TeamResponse]
    total: int
    page: int
    page_size: int


class TeamTemplateMemberResponse(BaseModel):
    name: str
    description: str
    role: str
    voice: str


class TeamTemplateResponse(BaseModel):
    id: str
    name: str
    description: str
    icon: str
    members: list[TeamTemplateMemberResponse]


class TeamTemplateListResponse(BaseModel):
    templates: list[TeamTemplateResponse]


class ApplyTeamTemplateRequest(BaseModel):
    team_name: str | None = Field(None, min_length=1, max_length=255)
