import ast
import inspect
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

import src.models
from src.enums.common import CountryCodeEnum, CurrencyEnum
from src.infrastructure.tenancy import (
    CROSS_WORKSPACE,
    WORKSPACE_SCOPED,
    bind_workspace,
    release_workspace,
)
from src.models.call import Call
from src.models.financial_archive import FinancialArchive
from src.models.workspace import Workspace
from src.services.financial_retention import financial_retention_deadline
from src.utils.time_utils import utcnow


def models_with_workspace_id() -> set[str]:
    root = Path(inspect.getfile(src.models)).parent
    found: set[str] = set()
    for path in root.glob("*.py"):
        for cls in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(cls, ast.ClassDef):
                continue
            if any(
                isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == "workspace_id"
                for n in cls.body
            ):
                found.add(cls.name)
    return found


def test_every_tenant_table_is_declared_scoped():
    declared = {m.__name__ for m in WORKSPACE_SCOPED}

    assert models_with_workspace_id()
    assert declared == models_with_workspace_id()


@pytest.mark.parametrize("reader", ["own", "other", "unbound"])
async def test_archived_finances_keep_their_tenant_boundary(db_session, reader):
    workspace_id = uuid4()
    now = utcnow()
    archive = FinancialArchive(
        workspace_id=workspace_id,
        country_code=CountryCodeEnum.RU,
        currency=CurrencyEnum.RUB,
        closed_at=now,
        retain_until=financial_retention_deadline(now, CountryCodeEnum.RU),
        wallet_balance_minor=12_345,
    )
    db_session.add(archive)
    await db_session.commit()
    token = bind_workspace(workspace_id if reader == "own" else uuid4()) if reader != "unbound" else None
    try:
        visible = list(await db_session.scalars(select(FinancialArchive).where(FinancialArchive.id == archive.id)))
    finally:
        if token is not None:
            release_workspace(token)
    assert [row.id for row in visible] == ([] if reader == "other" else [archive.id])


async def test_a_bound_request_cannot_read_another_workspaces_row(db_session, create_call, test_user):
    mine = await create_call()
    await db_session.commit()

    token = bind_workspace(uuid4())  # some OTHER workspace
    try:
        visible = (await db_session.execute(select(Call).where(Call.id == mine.id))).scalars().all()
    finally:
        release_workspace(token)

    assert visible == []


async def test_the_same_query_is_visible_to_its_own_workspace(db_session, create_call, test_user):
    mine = await create_call()
    await db_session.commit()

    token = bind_workspace(test_user.workspace_id)
    try:
        visible = (await db_session.execute(select(Call).where(Call.id == mine.id))).scalars().all()
    finally:
        release_workspace(token)

    assert [c.id for c in visible] == [mine.id]


async def test_an_unbound_sweep_still_sees_every_workspace(db_session, create_call):
    mine = await create_call()
    await db_session.commit()

    # No bind — this is how every scheduled money sweep runs.
    visible = (await db_session.execute(select(Call).where(Call.id == mine.id))).scalars().all()

    assert [c.id for c in visible] == [mine.id]


async def test_a_request_can_opt_out_explicitly(db_session, create_call):
    mine = await create_call()
    await db_session.commit()

    token = bind_workspace(uuid4())
    try:
        visible = (
            (
                await db_session.execute(
                    select(Call).where(Call.id == mine.id).execution_options(**{CROSS_WORKSPACE: True})
                )
            )
            .scalars()
            .all()
        )
    finally:
        release_workspace(token)

    assert [c.id for c in visible] == [mine.id]


async def test_the_filter_is_not_cached_across_two_different_workspaces(
    db_session,
    create_call,
    create_test_user,
    test_user,
):
    mine = await create_call()
    other_user = await create_test_user()
    theirs = await create_call(owner=other_user)
    await db_session.commit()

    token = bind_workspace(test_user.workspace_id)
    try:
        first = (await db_session.execute(select(Call))).scalars().all()
    finally:
        release_workspace(token)

    token = bind_workspace(other_user.workspace_id)
    try:
        second = (await db_session.execute(select(Call))).scalars().all()
    finally:
        release_workspace(token)

    assert [c.id for c in first] == [mine.id]
    assert [c.id for c in second] == [theirs.id]


async def test_an_eager_loaded_relationship_is_scoped_too(db_session, create_call, create_test_user, test_user):
    other_user = await create_test_user()
    await create_call(owner=other_user)
    await db_session.commit()

    token = bind_workspace(test_user.workspace_id)
    try:
        workspaces = (
            (
                await db_session.execute(
                    select(Workspace)
                    .options(selectinload(Workspace.calls))
                    .where(Workspace.id == other_user.workspace_id)
                    .execution_options(**{CROSS_WORKSPACE: False})
                )
            )
            .scalars()
            .all()
        )
    finally:
        release_workspace(token)

    leaked = [c.id for w in workspaces for c in w.calls]
    assert leaked == []


def test_every_authenticated_surface_binds_a_workspace():
    src_root = Path(inspect.getfile(src.models)).parent.parent
    binders = {
        path.relative_to(src_root).as_posix()
        for path in src_root.rglob("*.py")
        if "bind_workspace(" in path.read_text(encoding="utf-8")
        or "workspace_scope(" in path.read_text(encoding="utf-8")
    }

    assert "security/auth.py" in binders  # every HTTP route, via get_active_workspace
    assert "api/live.py" in binders  # dashboard + listen WebSockets
    assert "mcp_server.py" in binders  # MCP tool calls


def test_no_authenticated_websocket_resolves_a_workspace_without_binding_it():
    src_root = Path(inspect.getfile(src.models)).parent.parent
    unbound = []
    for path in (src_root / "api").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "@router.websocket" not in text:
            continue
        resolves = "auth.workspace.workspace_id" in text
        binds = "bind_workspace(" in text or "workspace_scope(" in text
        if resolves and not binds:
            unbound.append(path.name)

    assert unbound == []
