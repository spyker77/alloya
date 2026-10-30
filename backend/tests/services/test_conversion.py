import csv
import io
from datetime import UTC, datetime
from typing import ClassVar
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy import func, select

from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum, ConversionStatusEnum
from src.models.conversion_event import ConversionEvent
from src.models.workspace import Workspace
from src.services import conversion as conversion_module
from src.services.conversion import emit_attributed_conversion, emit_conversion, upload_pending_conversions
from src.utils.time_utils import utcnow

OCCURRED = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
OCCURRED_TS = int(OCCURRED.timestamp())


async def _make_workspace(db, attribution=None):
    ws = Workspace(
        name="WS",
        slug=f"ws-{uuid4().hex[:8]}",
        billing_currency=CurrencyEnum.RUB,
        attribution=attribution,
    )
    db.add(ws)
    await db.flush()
    return ws


async def _count_events(db, workspace_id):
    return (
        await db.execute(
            select(func.count()).select_from(ConversionEvent).where(ConversionEvent.workspace_id == workspace_id)
        )
    ).scalar_one()


class _FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx2.HTTPStatusError(
                "err",
                request=httpx2.Request("POST", "https://api-metrika.yandex.net/"),
                response=httpx2.Response(self.status_code, request=httpx2.Request("POST", "https://x/")),
            )


class _FakeClient:
    captured: ClassVar[list[dict]] = []

    def __init__(self, status_code: int = 200):
        self._status = status_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers=None, params=None, files=None, timeout=None):
        type(self).captured.append({"url": url, "headers": headers, "params": params, "files": files})
        return _FakeResponse(self._status)


def _mock_metrica(monkeypatch, status_code: int = 200):
    _FakeClient.captured = []
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_ENABLED", True)
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_OAUTH_TOKEN", "token123")
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_COUNTER_ID", "98765")
    monkeypatch.setattr("src.infrastructure.metrica.httpx2.AsyncClient", lambda: _FakeClient(status_code))
    monkeypatch.setattr("src.infrastructure.metrica.METRICA_MIN_WAIT", 0)
    monkeypatch.setattr("src.infrastructure.metrica.METRICA_MAX_WAIT", 0)


async def test_emit_is_idempotent(db_session):
    ws = await _make_workspace(db_session, {"ym_client_id": "111"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, utcnow())
    assert await _count_events(db_session, ws.id) == 1


async def test_emit_survives_dedup_and_caller_tx_continues(db_session):
    ws = await _make_workspace(db_session, {"ym_client_id": "111"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    other = await _make_workspace(db_session, {"ym_client_id": "222"})
    assert other.id is not None


async def test_emit_records_price_and_currency(db_session):
    ws = await _make_workspace(db_session, {"ym_client_id": "111"})
    await emit_conversion(
        db_session,
        ws.id,
        ConversionGoalEnum.PAID_SUBSCRIPTION,
        OCCURRED,
        price_minor=99000,
        currency="RUB",
    )
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.price_minor == 99000
    assert ev.currency == "RUB"
    assert ev.status == ConversionStatusEnum.PENDING


@pytest.mark.parametrize(
    "attribution",
    [
        None,
        {"landing_page": "/"},
        {"referrer": "chatgpt.com"},
        {"utm_source": "newsletter"},
        {"last_paid_gclid": "google"},
    ],
)
async def test_attributed_emit_skips_workspace_without_metrica_match(db_session, attribution):
    ws = await _make_workspace(db_session, attribution=attribution)
    emitted = await emit_attributed_conversion(db_session, ws.id, ConversionGoalEnum.ACTIVATION, OCCURRED)
    assert emitted is False
    assert await _count_events(db_session, ws.id) == 0


async def test_attributed_emit_records_event_with_price(db_session):
    ws = await _make_workspace(db_session, {"ym_client_id": "111"})
    emitted = await emit_attributed_conversion(
        db_session,
        ws.id,
        ConversionGoalEnum.PAID_SUBSCRIPTION,
        OCCURRED,
        price_minor=990000,
        currency="RUB",
    )
    assert emitted is True
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.price_minor == 990000
    assert ev.currency == "RUB"
    assert ev.occurred_at == OCCURRED


async def test_attributed_emit_derives_currency_from_workspace(db_session):
    ws = Workspace(
        name="WS",
        slug=f"ws-{uuid4().hex[:8]}",
        billing_currency=CurrencyEnum.BYN,
        attribution={"ym_client_id": "111"},
    )
    db_session.add(ws)
    await db_session.flush()
    await emit_attributed_conversion(
        db_session,
        ws.id,
        ConversionGoalEnum.PAID_SUBSCRIPTION,
        OCCURRED,
        price_minor=50000,
    )
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.currency == "BYN"


async def test_attributed_emit_dedupes_activation_per_workspace(db_session):
    ws = await _make_workspace(db_session, {"yclid": "abc"})
    await emit_attributed_conversion(db_session, ws.id, ConversionGoalEnum.ACTIVATION, OCCURRED)
    await emit_attributed_conversion(db_session, ws.id, ConversionGoalEnum.ACTIVATION, utcnow())
    assert await _count_events(db_session, ws.id) == 1


async def test_activation_and_paid_coexist_for_one_workspace(db_session):
    ws = await _make_workspace(db_session, {"ym_client_id": "111"})
    for goal in ConversionGoalEnum:
        await emit_attributed_conversion(db_session, ws.id, goal, OCCURRED)
        await emit_attributed_conversion(db_session, ws.id, goal, utcnow())
    events = list(
        (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalars()
    )
    assert len(events) == 4
    assert {event.goal for event in events} == set(ConversionGoalEnum)
    assert {event.occurred_at for event in events} == {OCCURRED}


async def test_upload_prefers_client_id_over_yclid(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID1", "yclid": "Y1", "last_yclid": "Y2"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["uploaded"] == 1
    assert len(_FakeClient.captured) == 1
    cap = _FakeClient.captured[0]
    assert cap["params"] == {"client_id_type": "CLIENT_ID"}
    body = cap["files"]["file"][1].decode()
    assert body.startswith("ClientID,Target,DateTime,Price,Currency")
    assert "CID1" in body and "Y1" not in body and "Y2" not in body


async def test_upload_falls_back_to_yclid(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"yclid": "YCLID-A"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await upload_pending_conversions(db_session)
    cap = _FakeClient.captured[0]
    assert cap["params"] is None
    body = cap["files"]["file"][1].decode()
    assert body.startswith("Yclid,Target,DateTime,Price,Currency")
    assert "YCLID-A" in body


async def test_upload_falls_back_to_last_yclid(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"last_yclid": "LAST-Y"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await upload_pending_conversions(db_session)
    body = _FakeClient.captured[0]["files"]["file"][1].decode()
    assert "LAST-Y" in body


@pytest.mark.parametrize(
    ("attribution", "header", "match"),
    [
        ({"referrer": "yandex.ru", "last_referrer": "chatgpt.com", "last_paid_yclid": "PAID"}, "Yclid", "PAID"),
        ({"yclid": "FIRST", "last_paid_yclid": "PAID"}, "Yclid", "FIRST"),
        ({"last_yclid": "LEGACY", "last_paid_yclid": "PAID"}, "Yclid", "PAID"),
        ({"ym_client_id": "CLIENT", "yclid": "FIRST", "last_paid_yclid": "PAID"}, "ClientID", "CLIENT"),
    ],
)
async def test_retained_paid_click_uses_existing_conversion_matching_priority(
    db_session,
    monkeypatch,
    attribution,
    header,
    match,
):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, attribution)
    assert await emit_attributed_conversion(db_session, ws.id, ConversionGoalEnum.ACTIVATION, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["uploaded"] == 1
    assert len(_FakeClient.captured) == 1
    body = _FakeClient.captured[0]["files"]["file"][1].decode()
    assert body.startswith(f"{header},Target,DateTime,Price,Currency\n{match},")


async def test_upload_splits_client_id_and_yclid_batches(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws_cid = await _make_workspace(db_session, {"ym_client_id": "CID"})
    ws_y = await _make_workspace(db_session, {"yclid": "YYY"})
    await emit_conversion(db_session, ws_cid.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await emit_conversion(db_session, ws_y.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["uploaded"] == 2
    assert len(_FakeClient.captured) == 2


async def test_upload_fails_event_without_match_key(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"utm_source": "yandex"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["skipped"] == 1
    assert len(_FakeClient.captured) == 0
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.status == ConversionStatusEnum.FAILED
    second = await upload_pending_conversions(db_session)
    assert second["skipped"] == 0


async def test_upload_marks_uploaded_on_200(db_session, monkeypatch):
    _mock_metrica(monkeypatch, status_code=200)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await upload_pending_conversions(db_session)
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.status == ConversionStatusEnum.UPLOADED
    assert ev.uploaded_at is not None


async def test_upload_retries_stays_pending_on_5xx(db_session, monkeypatch):
    _mock_metrica(monkeypatch, status_code=500)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["uploaded"] == 0
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    assert ev.status == ConversionStatusEnum.PENDING
    assert ev.attempts == 1


async def test_upload_fails_after_max_attempts(db_session, monkeypatch):
    _mock_metrica(monkeypatch, status_code=500)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    ev.attempts = 4
    await db_session.flush()
    await upload_pending_conversions(db_session)
    await db_session.refresh(ev)
    assert ev.attempts == 5
    assert ev.status == ConversionStatusEnum.FAILED


async def test_upload_skips_exhausted_failed_events(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    ev = (await db_session.execute(select(ConversionEvent).where(ConversionEvent.workspace_id == ws.id))).scalar_one()
    ev.status = ConversionStatusEnum.FAILED
    ev.attempts = 5
    await db_session.flush()
    result = await upload_pending_conversions(db_session)
    assert result == {"status": "ok", "uploaded": 0, "failed": 0, "skipped": 0}
    assert len(_FakeClient.captured) == 0


async def test_upload_noop_when_disabled(db_session, monkeypatch):
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_ENABLED", False)
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_OAUTH_TOKEN", "token")
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_COUNTER_ID", "1")
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    assert await upload_pending_conversions(db_session) == {"status": "skipped"}


async def test_upload_noop_when_no_token(db_session, monkeypatch):
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_ENABLED", True)
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_OAUTH_TOKEN", "")
    monkeypatch.setattr(conversion_module.CONFIG, "METRICA_COUNTER_ID", "1")
    assert (await upload_pending_conversions(db_session))["status"] == "skipped"


@pytest.mark.parametrize(
    "goal,target",
    [
        (ConversionGoalEnum.PAID_SUBSCRIPTION, "paid_subscription"),
        (ConversionGoalEnum.FIRST_RESOLVED_CALL, "first_resolved_call"),
    ],
)
async def test_csv_format_without_price(db_session, monkeypatch, goal, target):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID9"})
    await emit_conversion(db_session, ws.id, goal, OCCURRED)
    await upload_pending_conversions(db_session)
    body = _FakeClient.captured[0]["files"]["file"][1].decode()
    lines = body.strip().split("\n")
    assert lines[0] == "ClientID,Target,DateTime,Price,Currency"
    assert lines[1] == f"CID9,{target},{OCCURRED_TS},,"


@pytest.mark.parametrize(
    "goal,target",
    [
        (ConversionGoalEnum.PAID_SUBSCRIPTION, "paid_subscription"),
        (ConversionGoalEnum.FIRST_SUBSCRIPTION_PURCHASE, "first_subscription_purchase"),
    ],
)
async def test_csv_format_with_price(db_session, monkeypatch, goal, target):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID9"})
    await emit_conversion(
        db_session,
        ws.id,
        goal,
        OCCURRED,
        price_minor=99000,
        currency="RUB",
    )
    await upload_pending_conversions(db_session)
    body = _FakeClient.captured[0]["files"]["file"][1].decode()
    lines = body.strip().split("\n")
    assert lines[1] == f"CID9,{target},{OCCURRED_TS},990.00,RUB"


async def test_metrica_authorization_header(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    ws = await _make_workspace(db_session, {"ym_client_id": "CID"})
    await emit_conversion(db_session, ws.id, ConversionGoalEnum.PAID_SUBSCRIPTION, OCCURRED)
    await upload_pending_conversions(db_session)
    assert _FakeClient.captured[0]["headers"]["Authorization"] == "OAuth token123"


@pytest.mark.parametrize("status", [ConversionStatusEnum.PENDING, ConversionStatusEnum.UPLOADED])
def test_status_enum_values(status):
    assert isinstance(status.value, str)


async def test_upload_keeps_untrusted_identifiers_inside_one_csv_field(db_session, monkeypatch):
    _mock_metrica(monkeypatch)
    value = 'bad,"id"\nforged,first_resolved_call,1,999,RUB'
    for attribution in ({"ym_client_id": value}, {"yclid": value}):
        ws = await _make_workspace(db_session, attribution)
        await emit_conversion(db_session, ws.id, ConversionGoalEnum.FIRST_RESOLVED_CALL, OCCURRED)
    result = await upload_pending_conversions(db_session)
    assert result["uploaded"] == 2
    for request in _FakeClient.captured:
        rows = list(csv.reader(io.StringIO(request["files"]["file"][1].decode())))
        assert rows[1:] == [[value, "first_resolved_call", str(OCCURRED_TS), "", ""]]
