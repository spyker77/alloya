import asyncio
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError

from src.dependencies import TeamSvc, WorkspaceAdmin, WorkspaceMember
from src.infrastructure.storage import get_file_url
from src.models.team import Team
from src.schemas.team import (
    ApplyTeamTemplateRequest,
    TeamCreate,
    TeamListResponse,
    TeamMemberRef,
    TeamResponse,
    TeamTemplateListResponse,
    TeamTemplateMemberResponse,
    TeamTemplateResponse,
    TeamUpdate,
)
from src.schemas.team_template import TEAM_TEMPLATES, TeamTemplate
from src.services.team import current_entry_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/teams", tags=["teams"])


async def _sign_avatar(member) -> str | None:
    # DB stores S3 keys; return a signed URL (None → DiceBear fallback on the client).
    return await get_file_url(member.avatar_url) if member.avatar_url else None


async def _build_response(team: Team) -> TeamResponse:
    members = list(team.members)
    urls = await asyncio.gather(*(_sign_avatar(m) for m in members))
    return TeamResponse(
        id=team.id,
        name=team.name,
        description=team.description,
        entry_assistant_id=current_entry_id(members),
        members=[
            TeamMemberRef(id=m.id, name=m.name, description=m.description, voice=m.voice, avatar_url=url)
            for m, url in zip(members, urls, strict=True)
        ],
        created_at=team.created_at,
        updated_at=team.updated_at,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_team(data: TeamCreate, ws: WorkspaceMember, team_service: TeamSvc) -> TeamResponse:
    """Создаёт команду ассистентов. Имя должно быть уникальным в пределах рабочего пространства."""
    if await team_service.check_name_exists(data.name, ws.workspace_id, exclude_team_id=None):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Команда с именем «{data.name}» уже существует",
        )
    try:
        team = await team_service.create_team(data, ws.workspace_id)
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Команда была изменена параллельно — обновите страницу и повторите",
        ) from None
    return await _build_response(team)


@router.get("")
async def list_teams(
    ws: WorkspaceMember,
    team_service: TeamSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None, max_length=100),
) -> TeamListResponse:
    """Возвращает постраничный список команд с опциональным поиском по имени и описанию."""
    teams, total = await team_service.list_teams(ws.workspace_id, page, page_size, search=search)
    items = list(await asyncio.gather(*(_build_response(t) for t in teams)))
    return TeamListResponse(items=items, total=total, page=page, page_size=page_size)


def _template_to_response(template: TeamTemplate) -> TeamTemplateResponse:
    return TeamTemplateResponse(
        id=template.id,
        name=template.name,
        description=template.description,
        icon=template.icon,
        members=[
            TeamTemplateMemberResponse(name=m.name, description=m.description, role=m.role.value, voice=m.voice.value)
            for m in template.members
        ],
    )


@router.get("/templates")
async def list_team_templates(ws: WorkspaceMember) -> TeamTemplateListResponse:
    """Возвращает каталог готовых шаблонов команд по отраслям (стоматология, автосервис и т.д.)."""
    return TeamTemplateListResponse(templates=[_template_to_response(t) for t in TEAM_TEMPLATES.values()])


@router.post("/templates/{template_id}/apply", status_code=status.HTTP_201_CREATED)
async def apply_team_template(
    template_id: str,
    data: ApplyTeamTemplateRequest,
    ws: WorkspaceMember,
    team_service: TeamSvc,
) -> TeamResponse:
    """Создаёт команду из шаблона: заводит ассистентов-участников по ролям и группирует их в команду."""
    team = await team_service.apply_template(template_id, ws.workspace_id, team_name=data.team_name)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Шаблон команды не найден")
    return await _build_response(team)


@router.get("/{team_id}")
async def get_team(team_id: UUID, ws: WorkspaceMember, team_service: TeamSvc) -> TeamResponse:
    """Возвращает команду и её состав."""
    team = await team_service.get_team_by_id(team_id, ws.workspace_id)
    if not team:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
    return await _build_response(team)


@router.patch("/{team_id}")
async def update_team(team_id: UUID, data: TeamUpdate, ws: WorkspaceMember, team_service: TeamSvc) -> TeamResponse:
    """Частично обновляет команду. Передайте только изменяемые поля."""
    if data.name:
        existing = await team_service.get_team_by_id(team_id, ws.workspace_id)
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
        if data.name != existing.name and await team_service.check_name_exists(
            data.name, ws.workspace_id, exclude_team_id=team_id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=f"Команда с именем «{data.name}» уже существует"
            )

    try:
        team = await team_service.update_team(team_id, data, ws.workspace_id)
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Команда была изменена параллельно — обновите страницу и повторите",
        ) from None
    if not team:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
    return await _build_response(team)


@router.post("/{team_id}/clone", status_code=status.HTTP_201_CREATED)
async def clone_team(team_id: UUID, ws: WorkspaceMember, team_service: TeamSvc) -> TeamResponse:
    """Дублирует команду с собственными копиями ассистентов-участников."""
    team = await team_service.clone_team(team_id, ws.workspace_id)
    if not team:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
    return await _build_response(team)


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(team_id: UUID, ws: WorkspaceAdmin, team_service: TeamSvc) -> None:
    """Удаляет команду. Ассистенты-участники сохраняются — удаляется только сама команда."""
    deleted = await team_service.delete_team(team_id, ws.workspace_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
