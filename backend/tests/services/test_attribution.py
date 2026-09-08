from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.attribution import WorkspaceAttribution
from src.services.user import UserService
from src.services.workspace import WorkspaceService


async def _workspace_of(db, user_id):
    ws_id = (
        await db.execute(select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == user_id))
    ).scalar_one()
    return await db.get(Workspace, ws_id)


async def test_register_stores_first_touch_attribution(db_session):
    attribution = WorkspaceAttribution(
        yclid="9876543210123456789",
        utm_source="yandex",
        utm_campaign="brand-2026",
        ym_client_id="1697012345123456789",
        landing_page="/solutions/clinics",
        captured_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    user = await UserService(db_session).create_user(
        email="attr@example.com",
        password="password123",
        attribution=attribution,
    )
    ws = await _workspace_of(db_session, user.id)
    assert ws.attribution["yclid"] == "9876543210123456789"
    assert ws.attribution["utm_source"] == "yandex"
    assert ws.attribution["ym_client_id"] == "1697012345123456789"
    assert ws.attribution["captured_at"] == "2026-06-01T12:00:00Z"
    assert "gclid" not in ws.attribution


async def test_register_stores_last_touch_when_present(db_session):
    attribution = WorkspaceAttribution(
        yclid="111",
        utm_source="yandex",
        last_yclid="222",
        last_utm_source="vk",
        last_landing_page="/pricing",
    )
    user = await UserService(db_session).create_user(
        email="lasttouch@example.com",
        password="password123",
        attribution=attribution,
    )
    ws = await _workspace_of(db_session, user.id)
    assert ws.attribution["yclid"] == "111"
    assert ws.attribution["last_yclid"] == "222"
    assert ws.attribution["last_utm_source"] == "vk"


@pytest.mark.parametrize("referrer", [None, "https://yandex.ru/search?text=private"])
async def test_register_preserves_entry_and_last_non_direct_touch_without_referrer_queries(db_session, referrer):
    attribution = WorkspaceAttribution(
        referrer=referrer,
        landing_page="/platform?email=private#secret",
        captured_at=datetime(2026, 9, 1, tzinfo=UTC),
        last_referrer="https://chatgpt.com/c/private-conversation?token=secret",
        last_landing_page="/pricing?private=secret",
        last_captured_at=datetime(2026, 9, 8, tzinfo=UTC),
        last_paid_yclid="paid-y",
        last_paid_gclid="paid-g",
    )
    user = await UserService(db_session).create_user(
        email="referrer@example.com",
        password="password123",
        attribution=attribution,
    )
    await db_session.flush()
    ws = await _workspace_of(db_session, user.id)
    await db_session.refresh(ws)
    assert ws.attribution == {
        **({"referrer": "yandex.ru"} if referrer else {}),
        "landing_page": "/platform",
        "captured_at": "2026-09-01T00:00:00Z",
        "last_referrer": "chatgpt.com",
        "last_landing_page": "/pricing",
        "last_captured_at": "2026-09-08T00:00:00Z",
        "last_paid_yclid": "paid-y",
        "last_paid_gclid": "paid-g",
    }


async def test_register_without_attribution_stores_null(db_session):
    user = await UserService(db_session).create_user(email="organic@example.com", password="password123")
    ws = await _workspace_of(db_session, user.id)
    assert ws.attribution is None


async def test_invite_join_does_not_touch_attribution(db_session, test_user):
    # Joining an existing workspace must never overwrite its original attribution.
    host_ws = await db_session.get(Workspace, test_user.workspace_id)
    host_ws.attribution = {"utm_source": "original"}
    await db_session.flush()
    invite = await WorkspaceService(db_session).create_invite(test_user.workspace_id, test_user.user.id)
    await UserService(db_session).create_user(
        email="joiner@example.com",
        password="password123",
        invite_code=invite.code,
        attribution=WorkspaceAttribution(utm_source="hijack"),
    )
    await db_session.refresh(host_ws)
    assert host_ws.attribution == {"utm_source": "original"}
