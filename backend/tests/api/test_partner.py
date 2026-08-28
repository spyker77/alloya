import uuid
from datetime import timedelta

from tests.services.test_partner import _add_payment, _make_workspace

from src.config import CONFIG
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.models.partner import PartnerStatement
from src.utils.time_utils import utcnow


async def test_partner_stats_ok_for_admin(test_client, auth_headers):
    response = await test_client.get("/partner/stats", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert "referral_code" in body and "accrued" in body and "statements" in body


async def test_partner_stats_returns_the_referred_customers_money(test_client, auth_headers, db_session, test_user):
    client = await _make_workspace(
        db_session,
        "RouteCo",
        partner_id=test_user.workspace_id,
        created_at=utcnow() - timedelta(days=200),
    )
    await _add_payment(db_session, client.id, 300_000_00, paid_at=utcnow())
    await db_session.commit()

    body = (await test_client.get("/partner/stats", headers=auth_headers)).json()

    assert body["accrued"][0]["active_mrr"] > 0
    assert body["accrued"][0]["customers"]


async def test_partner_stats_forbidden_for_member(test_client, create_auth_headers):
    headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.get("/partner/stats", headers=headers)
    assert response.status_code == 403  # financial data is owner/admin only


async def test_partner_stats_requires_auth(test_client):
    response = await test_client.get("/partner/stats")
    assert response.status_code == 401


async def test_pay_statement_internal(test_client, db_session, test_user):
    now = utcnow()
    stmt = PartnerStatement(
        partner_workspace_id=test_user.workspace_id,
        period_start=now - timedelta(days=40),
        period_end=now - timedelta(days=10),
        currency=CurrencyEnum.RUB,
        tier=PartnerTierEnum.CONSULTANT,
        gross_commission=50_000,
        line_items=[],
        status=PartnerStatementStatusEnum.CONFIRMED,
        confirmed_at=now,
    )
    db_session.add(stmt)
    await db_session.flush()
    resp = await test_client.post(
        f"/partner/statements/{stmt.id}/pay",
        json={"paid_amount": 50_000, "payout_reference": "ref-1"},
        headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
    )
    assert resp.status_code == 204
    await db_session.refresh(stmt)
    assert stmt.status == PartnerStatementStatusEnum.PAID
    assert stmt.paid_amount == 50_000


async def test_pay_statement_twice_conflicts(test_client, db_session, test_user):
    now = utcnow()
    stmt = PartnerStatement(
        partner_workspace_id=test_user.workspace_id,
        period_start=now - timedelta(days=40),
        period_end=now - timedelta(days=10),
        currency=CurrencyEnum.RUB,
        tier=PartnerTierEnum.CONSULTANT,
        gross_commission=50_000,
        line_items=[],
        status=PartnerStatementStatusEnum.CONFIRMED,
        confirmed_at=now,
    )
    db_session.add(stmt)
    await db_session.flush()
    headers = {"X-Internal-Key": CONFIG.INTERNAL_API_KEY}
    first = await test_client.post(f"/partner/statements/{stmt.id}/pay", json={"paid_amount": 50_000}, headers=headers)
    assert first.status_code == 204
    second = await test_client.post(f"/partner/statements/{stmt.id}/pay", json={"paid_amount": 99_999}, headers=headers)
    assert second.status_code == 409  # recorded payout must never be overwritten
    await db_session.refresh(stmt)
    assert stmt.paid_amount == 50_000


async def test_pay_statement_over_gross_rejected(test_client, db_session, test_user):
    now = utcnow()
    stmt = PartnerStatement(
        partner_workspace_id=test_user.workspace_id,
        period_start=now - timedelta(days=40),
        period_end=now - timedelta(days=10),
        currency=CurrencyEnum.RUB,
        tier=PartnerTierEnum.CONSULTANT,
        gross_commission=20_000,
        line_items=[],
        status=PartnerStatementStatusEnum.CONFIRMED,
        confirmed_at=now,
    )
    db_session.add(stmt)
    await db_session.flush()
    resp = await test_client.post(
        f"/partner/statements/{stmt.id}/pay",
        json={"paid_amount": 20_001},
        headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
    )
    assert resp.status_code == 422
    await db_session.refresh(stmt)
    assert stmt.status == PartnerStatementStatusEnum.CONFIRMED  # rejected payout never mutates the statement


async def test_pay_statement_rejects_non_positive_amount(test_client):
    resp = await test_client.post(
        f"/partner/statements/{uuid.uuid4()}/pay",
        json={"paid_amount": 0},
        headers={"X-Internal-Key": CONFIG.INTERNAL_API_KEY},
    )
    assert resp.status_code == 422


async def test_pay_statement_wrong_key(test_client):
    resp = await test_client.post(
        f"/partner/statements/{uuid.uuid4()}/pay",
        json={"paid_amount": 1, "payout_reference": None},
        headers={"X-Internal-Key": "wrong-key"},
    )
    assert resp.status_code == 403
