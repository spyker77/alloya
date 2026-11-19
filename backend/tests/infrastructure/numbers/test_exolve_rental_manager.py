from unittest.mock import AsyncMock, MagicMock

import pytest

from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.services.numbers import (
    AttachedRental,
    NumberManagementError,
    RentalAttachSpec,
    RentalCategoryUnavailableError,
)

_PURCHASE_FLAG = "src.infrastructure.numbers.exolve_rental_manager.CONFIG.EXOLVE_ALLOW_NUMBER_PURCHASE"
_STATIC_IP_CFG = "src.infrastructure.numbers.exolve_rental_manager.CONFIG.LIVEKIT_SIP_STATIC_IP"


def _delete_awaits(api: MagicMock) -> list:
    return [c for c in api.post_idempotent.await_args_list if c.args[0] == "v1/Delete"]


def _api(**responses) -> MagicMock:
    api = MagicMock()
    api.post_idempotent = AsyncMock(side_effect=lambda path, body: responses[path])
    api.post_non_idempotent = AsyncMock(side_effect=lambda path, body: responses[path])
    return api


def _manager(api: MagicMock) -> ExolveRentalManager:
    m = ExolveRentalManager(http_client=MagicMock())
    m._api = api
    return m


_SPEC = RentalAttachSpec(country_code="RU", category_name="1104:10000", region_id="10230")


async def test_list_catalog_folds_type_and_category():
    api = _api(
        **{
            "reference/v1/GetList": {
                "categories": [{"type_id": 1104, "category_id": 10000, "type_name": "DEF", "category_name": "REGULAR"}]
            }
        }
    )
    catalog = await _manager(api).list_catalog("RU")
    assert catalog.categories[0].name == "1104:10000"


async def test_list_regions_maps_reference_regions():
    api = _api(**{"reference/v1/GetList": {"regions": [{"region_id": 10230, "description": "Москва"}]}})
    regions = await _manager(api).list_regions("RU", "1104:10000")
    assert regions[0].region_id == "10230"
    assert regions[0].name == "Москва"


async def test_quote_returns_live_getfree_price():
    api = _api(
        **{"v1/GetFree": {"numbers": [{"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590}]}}
    )
    q = await _manager(api).quote(_SPEC)
    assert q.monthly_fee_minor == 15000
    assert q.setup_fee_minor == 59000
    api.post_non_idempotent.assert_not_awaited()


async def test_list_available_returns_browseable_pool():
    api = _api(
        **{
            "v1/GetFree": {
                "numbers": [
                    {"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590},
                    {"number_code": "79300655935", "subscription_fee": 210, "install_fee": 990},
                ]
            }
        }
    )
    nums = await _manager(api).list_available(_SPEC, limit=5)
    assert [n.e164_number for n in nums] == ["+79300655934", "+79300655935"]
    assert nums[0].monthly_fee_minor == 15000
    assert nums[1].setup_fee_minor == 99000


async def test_quote_unavailable_when_no_free_numbers():
    api = _api(**{"v1/GetFree": {"numbers": []}})
    with pytest.raises(RentalCategoryUnavailableError):
        await _manager(api).quote(_SPEC)


async def test_attach_is_gated_off_by_default(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, False)
    api = _api()
    with pytest.raises(NumberManagementError, match="purchase is disabled"):
        await _manager(api).attach(_SPEC)
    api.post_idempotent.assert_not_awaited()
    api.post_non_idempotent.assert_not_awaited()


async def test_attach_buys_when_enabled(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    monkeypatch.setattr(_STATIC_IP_CFG, "203.0.113.9")
    api = _api(
        **{
            "v1/GetFree": {"numbers": [{"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590}]},
            "v1/Lock": {"Id": 1001884},
            "v1/Buy": {},
            "v1/SetCallForwarding": {},
        }
    )
    attached = await _manager(api).attach(_SPEC)
    assert attached.e164_number == "+79300655934"
    assert attached.provider_resource_id == "79300655934"
    assert attached.monthly_fee_minor == 15000
    assert attached.setup_fee_minor == 59000
    api.post_non_idempotent.assert_any_await("v1/Buy", {"number_code": 79300655934, "reserve_uid": 1001884})


async def test_attach_unavailable_when_no_free_numbers(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = _api(**{"v1/GetFree": {"numbers": []}})
    with pytest.raises(RentalCategoryUnavailableError):
        await _manager(api).attach(_SPEC)


async def test_attach_buys_the_chosen_number(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    monkeypatch.setattr(_STATIC_IP_CFG, "203.0.113.9")
    api = _api(
        **{
            "v1/GetFree": {
                "numbers": [
                    {"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590},
                    {"number_code": "79300655999", "subscription_fee": 990, "install_fee": 990},
                ]
            },
            "v1/Lock": {"Id": 1001884},
            "v1/Buy": {},
            "v1/SetCallForwarding": {},
        }
    )
    spec = RentalAttachSpec(country_code="RU", category_name="1104:10000", region_id="10230", number_code="79300655999")
    attached = await _manager(api).attach(spec)
    assert attached.e164_number == "+79300655999"
    assert attached.monthly_fee_minor == 99000
    api.post_non_idempotent.assert_any_await("v1/Buy", {"number_code": 79300655999, "reserve_uid": 1001884})


async def test_attach_unavailable_when_chosen_number_gone(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = _api(**{"v1/GetFree": {"numbers": [{"number_code": "79300655934", "subscription_fee": 150}]}})
    spec = RentalAttachSpec(country_code="RU", category_name="1104:10000", region_id="10230", number_code="79300655999")
    with pytest.raises(RentalCategoryUnavailableError):
        await _manager(api).attach(spec)
    api.post_non_idempotent.assert_not_awaited()


async def test_attach_unlocks_reservation_when_buy_fails(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = MagicMock()
    api.post_idempotent = AsyncMock(return_value={"numbers": [{"number_code": "79300655934", "subscription_fee": 150}]})

    async def _non_idem(path, body):
        if path == "v1/Lock":
            return {"Id": 1001884}
        if path == "v1/Buy":
            raise NumberManagementError("Exolve v1/Buy server error: HTTP 500", status_code=500)
        return {}

    api.post_non_idempotent = AsyncMock(side_effect=_non_idem)

    with pytest.raises(NumberManagementError, match="Buy"):
        await _manager(api).attach(_SPEC)
    api.post_non_idempotent.assert_any_await("v1/Unlock", {"number_code": 79300655934, "uid": 1001884})


async def test_attach_buy_error_survives_unlock_failure(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = MagicMock()
    api.post_idempotent = AsyncMock(return_value={"numbers": [{"number_code": "79300655934"}]})

    async def _non_idem(path, body):
        if path == "v1/Lock":
            return {"Id": 1001884}
        raise NumberManagementError(f"Exolve {path} server error: HTTP 500", status_code=500)

    api.post_non_idempotent = AsyncMock(side_effect=_non_idem)

    with pytest.raises(NumberManagementError, match="Buy"):
        await _manager(api).attach(_SPEC)


async def test_reclaim_reapplies_forwarding_to_the_pooled_did_without_purchase(monkeypatch):
    monkeypatch.setattr(_STATIC_IP_CFG, "203.0.113.9")
    api = _api(**{"v1/SetCallForwarding": {}})
    rental = AttachedRental(provider_resource_id="79300655934", e164_number="+79300655934", monthly_fee_minor=15000)
    await _manager(api).ensure_forwarding(rental)
    api.post_non_idempotent.assert_not_awaited()
    api.post_idempotent.assert_awaited_once_with(
        "v1/SetCallForwarding",
        {
            "number_code": 79300655934,
            "call_forwarding_type": 6,
            "call_forwarding_ip_statics": {
                "redirect_type": 1,
                "ip_statics": [{"ip": "203.0.113.9", "port": 5060, "timeout": 60, "did": 79300655934}],
            },
        },
    )


async def test_attach_raises_without_delete_when_forwarding_fails(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    monkeypatch.setattr(_STATIC_IP_CFG, "203.0.113.9")
    api = MagicMock()
    api.post_non_idempotent = AsyncMock(side_effect=lambda path, body: {"Id": 1001884} if path == "v1/Lock" else {})

    async def _idem(path, body):
        if path == "v1/GetFree":
            return {"numbers": [{"number_code": "79300655934", "subscription_fee": 150}]}
        if path == "v1/SetCallForwarding":
            raise NumberManagementError("Exolve v1/SetCallForwarding client error: HTTP 400", status_code=400)
        raise AssertionError(f"unexpected idempotent call: {path}")

    api.post_idempotent = AsyncMock(side_effect=_idem)

    with pytest.raises(NumberManagementError, match="SetCallForwarding"):
        await _manager(api).attach(_SPEC)
    assert _delete_awaits(api) == []


async def test_attach_raises_without_delete_when_target_ip_unset(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    monkeypatch.setattr(_STATIC_IP_CFG, "")
    api = _api(
        **{
            "v1/GetFree": {"numbers": [{"number_code": "79300655934", "subscription_fee": 150}]},
            "v1/Lock": {"Id": 1001884},
            "v1/Buy": {},
        }
    )
    with pytest.raises(NumberManagementError, match="LIVEKIT_SIP_STATIC_IP"):
        await _manager(api).attach(_SPEC)
    assert _delete_awaits(api) == []
