from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.services.numbers import SipTestResult, UnsupportedCountryError
from src.taskiq.tasks.maintenance import (
    cleanup_stale_call_sessions_task,
    healthcheck_byoc_sip_trunks_task,
    reconcile_telephony_costs_task,
)


@pytest.mark.parametrize("stale_count", [0, 3], ids=["none_stale", "some_stale"])
async def test_cleanup_stale_call_sessions_task_success(db_session, stale_count):
    with patch("src.taskiq.tasks.maintenance.CallSessionService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.cleanup_stale_sessions = AsyncMock(return_value=stale_count)
        mock_service_class.return_value = mock_service

        result = await cleanup_stale_call_sessions_task()

    assert result["stale_sessions_cleaned"] == stale_count


async def test_cleanup_stale_call_sessions_task_exception(db_session):
    with patch("src.taskiq.tasks.maintenance.CallSessionService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.cleanup_stale_sessions = AsyncMock(side_effect=Exception("DB timeout"))
        mock_service_class.return_value = mock_service

        result = await cleanup_stale_call_sessions_task()

    assert result["status"] == "error"
    assert "DB timeout" in result["message"]


@pytest.mark.parametrize(
    "return_value,side_effect,expected",
    [
        ({"reconciled": 5}, None, {"reconciled": 5}),
        (None, Exception("Twilio API down"), {"status": "error"}),
    ],
    ids=["success", "exception"],
)
async def test_reconcile_telephony_costs_task(return_value, side_effect, expected):
    with patch("src.taskiq.tasks.maintenance.TelephonyCostReconciler") as mock_cls:
        mock_reconciler = MagicMock()
        if side_effect:
            mock_reconciler.reconcile = AsyncMock(side_effect=side_effect)
        else:
            mock_reconciler.reconcile = AsyncMock(return_value=return_value)
        mock_cls.return_value = mock_reconciler

        result = await reconcile_telephony_costs_task()

    if side_effect:
        assert result["status"] == "error"
        assert str(side_effect) in result["message"]
    else:
        assert result == expected


def _stub_manager(*results: SipTestResult):
    iterator = iter(results)

    class _M:
        async def test_byoc_sip(self, attached):
            return next(iterator)

    return _M()


async def test_healthcheck_records_results_on_each_active_byoc_row(db_session, create_phone_number, monkeypatch):
    active_a = await create_phone_number(
        phone_number="+74951230070",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-70",
    )
    active_b = await create_phone_number(
        phone_number="+74951230071",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-71",
    )
    # Excluded: non-BYOC, FAILED, BYOC without resource_id.
    await create_phone_number(
        phone_number="+74951230072",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    await create_phone_number(
        phone_number="+74951230073",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_provider_resource_id="vox-73",
    )
    await create_phone_number(
        phone_number="+74951230074",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id=None,
    )

    manager = _stub_manager(
        SipTestResult(succeeded=True, latency_ms=42),
        SipTestResult(succeeded=False, reason="SIP 408: Timeout"),
    )
    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: manager)

    result = await healthcheck_byoc_sip_trunks_task()

    assert result == {"checked": 2, "ok": 1, "failed": 1, "skipped": 0}

    await db_session.refresh(active_a)
    await db_session.refresh(active_b)
    assert active_a.last_test_result["succeeded"] is True
    assert active_b.last_test_result["succeeded"] is False
    assert "Timeout" in active_b.last_test_result["reason"]


async def test_healthcheck_does_not_auto_transition_on_failure(db_session, create_phone_number, monkeypatch):
    phone = await create_phone_number(
        phone_number="+74951230080",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-80",
    )
    manager = _stub_manager(SipTestResult(succeeded=False, reason="SIP 401"))
    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: manager)

    await healthcheck_byoc_sip_trunks_task()

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.last_test_result["succeeded"] is False


async def test_healthcheck_provider_exception_skips_row_without_aborting_sweep(
    db_session, create_phone_number, monkeypatch
):
    await create_phone_number(
        phone_number="+74951230090",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-90",
    )
    b = await create_phone_number(
        phone_number="+74951230091",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-91",
    )

    async def flaky_test(self, attached):
        if attached.provider_resource_id == "vox-90":
            raise RuntimeError("Voximplant 503")
        return SipTestResult(succeeded=True, latency_ms=10)

    class _M:
        test_byoc_sip = flaky_test

    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: _M())

    result = await healthcheck_byoc_sip_trunks_task()

    assert result["checked"] == 2
    assert result["skipped"] == 1
    assert result["ok"] == 1
    await db_session.refresh(b)
    assert b.last_test_result["succeeded"] is True


async def test_healthcheck_unsupported_country_skips_row(db_session, create_phone_number, monkeypatch):
    await create_phone_number(
        phone_number="+74951230100",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-100",
    )

    def raising_factory(_e164):
        raise UnsupportedCountryError("no manager for prefix")

    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", raising_factory)

    result = await healthcheck_byoc_sip_trunks_task()
    assert result == {"checked": 1, "ok": 0, "failed": 0, "skipped": 1}


async def test_healthcheck_empty_workspace_returns_zeros(db_session, monkeypatch):
    monkeypatch.setattr(
        "src.taskiq.tasks.maintenance.get_number_manager",
        lambda _e: pytest.fail("should not be called when no rows"),
    )
    result = await healthcheck_byoc_sip_trunks_task()
    assert result == {"checked": 0, "ok": 0, "failed": 0, "skipped": 0}
