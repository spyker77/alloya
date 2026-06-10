import logging
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.infrastructure.db import get_db
from src.models.assistant import Assistant
from src.models.team import Team
from src.schemas.assistant import AssistantCreate
from src.schemas.role_config import ROLE_CONFIGS
from src.schemas.team import TeamCreate, TeamUpdate
from src.schemas.team_template import TEAM_TEMPLATES, TeamTemplateMember
from src.services.assistant import AssistantService
from src.utils.db_utils import paginate
from src.utils.naming import generate_clone_name

logger = logging.getLogger(__name__)


def current_entry_id(members: list[Assistant]) -> UUID | None:
    return next((m.id for m in members if m.is_team_entry), None)


class TeamService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_team_by_id(self, team_id: UUID, workspace_id: UUID) -> Team | None:
        result = await self.db.execute(
            select(Team)
            .options(selectinload(Team.members))
            .where(Team.id == team_id, Team.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def list_teams(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
        search: str | None = None,
    ) -> tuple[list[Team], int]:
        conditions = [Team.workspace_id == workspace_id]
        if search:
            pattern = f"%{search}%"
            conditions.append(or_(Team.name.ilike(pattern), Team.description.ilike(pattern)))

        query = select(Team).options(selectinload(Team.members)).where(*conditions).order_by(Team.created_at.desc())
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def check_name_exists(self, name: str, workspace_id: UUID, exclude_team_id: UUID | None) -> bool:
        clause = exists().where(Team.workspace_id == workspace_id, Team.name == name)
        if exclude_team_id:
            clause = clause.where(Team.id != exclude_team_id)
        result = await self.db.execute(select(clause))
        return bool(result.scalar())

    async def _resolve_members(self, member_ids: list[UUID], workspace_id: UUID) -> list[Assistant]:
        if not member_ids:
            return []
        result = await self.db.execute(
            select(Assistant).where(Assistant.id.in_(member_ids), Assistant.workspace_id == workspace_id)
        )
        return list(result.scalars().all())

    @staticmethod
    def _resolve_entry(requested: UUID | None, members: list[Assistant]) -> UUID | None:
        member_ids = {m.id for m in members}
        if requested is not None:
            if requested not in member_ids:
                raise HTTPException(status_code=422, detail="Входящий ассистент должен быть участником команды")
            return requested
        return members[0].id if members else None

    async def _flag_entry(self, team_id: UUID, entry_id: UUID | None) -> None:
        await self.db.execute(update(Assistant).where(Assistant.team_id == team_id).values(is_team_entry=False))
        if entry_id is not None:
            await self.db.execute(update(Assistant).where(Assistant.id == entry_id).values(is_team_entry=True))

    async def create_team(self, data: TeamCreate, workspace_id: UUID) -> Team:
        members = await self._resolve_members(data.member_ids, workspace_id)
        losing_team_ids = {m.team_id for m in members if m.team_id is not None}
        if losing_team_ids:
            await self.db.execute(select(Team.id).where(Team.id.in_(losing_team_ids)).with_for_update())
        entry_id = self._resolve_entry(data.entry_assistant_id, members)
        team = Team(workspace_id=workspace_id, name=data.name, description=data.description, members=members)
        self.db.add(team)
        await self.db.flush()
        await self._flag_entry(team.id, entry_id)
        await self.db.commit()
        return await self.get_team_by_id(team.id, workspace_id)

    async def update_team(self, team_id: UUID, data: TeamUpdate, workspace_id: UUID) -> Team | None:
        await self.db.execute(
            select(Team.id).where(Team.id == team_id, Team.workspace_id == workspace_id).with_for_update()
        )
        team = await self.get_team_by_id(team_id, workspace_id)  # eager-loads members for safe reassignment
        if not team:
            return None

        old_entry_id = current_entry_id(team.members)  # captured before membership changes
        update_data = data.model_dump(exclude_unset=True)
        if "name" in update_data:
            team.name = update_data["name"]
        if "description" in update_data:
            team.description = update_data["description"]
        if "member_ids" in update_data:
            team.members = await self._resolve_members(update_data["member_ids"] or [], workspace_id)
        await self.db.flush()  # settle team_id on added/removed members before flagging

        # A dropped entry is now teamless, so _flag_entry's team_id filter can't reach it.
        if old_entry_id and old_entry_id not in {m.id for m in team.members}:
            await self.db.execute(update(Assistant).where(Assistant.id == old_entry_id).values(is_team_entry=False))

        if "entry_assistant_id" in update_data:
            await self._flag_entry(team_id, self._resolve_entry(update_data["entry_assistant_id"], team.members))
        elif "member_ids" in update_data:
            member_ids = {m.id for m in team.members}
            entry_id = old_entry_id if old_entry_id in member_ids else (team.members[0].id if team.members else None)
            await self._flag_entry(team_id, entry_id)

        await self.db.commit()
        logger.info(f"Updated team {team_id}")
        return await self.get_team_by_id(team_id, workspace_id)

    async def _unique_team_name(self, base: str, workspace_id: UUID) -> str:
        name = base
        suffix = 2
        while await self.check_name_exists(name, workspace_id, exclude_team_id=None):
            name = f"{base} {suffix}"
            suffix += 1
        return name

    @staticmethod
    def _member_assistant_create(member: TeamTemplateMember) -> AssistantCreate:
        role_cfg = ROLE_CONFIGS[member.role]
        return AssistantCreate(
            name=member.name,
            description=member.description,
            system_prompt=role_cfg.default_prompt,
            language=role_cfg.default_language,
            voice=member.voice,
            amplua=member.amplua,
            llm_model=DEFAULT_REALTIME_MODEL,
            vad_mode=role_cfg.default_vad_mode,
            silence_timeout_seconds=role_cfg.default_silence_timeout_seconds,
            max_duration_seconds=role_cfg.default_max_duration_seconds,
            first_message=role_cfg.default_first_message,
            first_message_mode=role_cfg.default_first_message_mode,
            enabled_builtin_tools=list(role_cfg.default_enabled_builtin_tools),
            recording_enabled=False,
            role_type=member.role,
        )

    async def apply_template(self, template_id: str, workspace_id: UUID, team_name: str | None = None) -> Team | None:
        template = TEAM_TEMPLATES.get(template_id)
        if template is None:
            return None

        assistant_service = AssistantService(self.db)
        members = [
            await assistant_service.stage_assistant(self._member_assistant_create(member), workspace_id)
            for member in template.members
        ]
        resolved_name = await self._unique_team_name(team_name or template.name, workspace_id)
        team = Team(workspace_id=workspace_id, name=resolved_name, description=template.description, members=members)
        self.db.add(team)
        await self.db.flush()
        await self._flag_entry(team.id, members[0].id if members else None)
        await self.db.commit()
        return await self.get_team_by_id(team.id, workspace_id)

    async def clone_team(self, team_id: UUID, workspace_id: UUID) -> Team | None:
        source = await self.get_team_by_id(team_id, workspace_id)
        if not source:
            return None

        assistant_service = AssistantService(self.db)
        member_clones: dict[UUID, Assistant] = {}
        for member in source.members:
            clone = await assistant_service.clone_assistant(member.id, workspace_id)
            if clone is not None:
                member_clones[member.id] = clone

        members = list(member_clones.values())
        source_entry_id = current_entry_id(source.members)
        cloned_entry = member_clones.get(source_entry_id) if source_entry_id else None
        entry_id = cloned_entry.id if cloned_entry else (members[0].id if members else None)

        clone_name = await generate_clone_name(
            source.name,
            lambda name: self.check_name_exists(name, workspace_id, exclude_team_id=None),
            max_length=255,
        )
        team = Team(workspace_id=workspace_id, name=clone_name, description=source.description, members=members)
        self.db.add(team)
        await self.db.flush()
        await self._flag_entry(team.id, entry_id)
        await self.db.commit()
        logger.info(f"Cloned team {team_id} -> {team.id}")
        return await self.get_team_by_id(team.id, workspace_id)

    async def delete_team(self, team_id: UUID, workspace_id: UUID) -> bool:
        team = await self.get_team_by_id(team_id, workspace_id)
        if not team:
            return False
        await self.db.execute(update(Assistant).where(Assistant.team_id == team_id).values(is_team_entry=False))
        await self.db.execute(delete(Team).where(Team.id == team_id))
        await self.db.commit()
        logger.info(f"Deleted team {team_id}")
        return True


async def get_team_service(db: AsyncSession = Depends(get_db)) -> TeamService:
    return TeamService(db)
