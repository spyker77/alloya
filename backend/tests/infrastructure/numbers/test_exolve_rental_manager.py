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
_OWNED = AttachedRental(provider_resource_id="79991234567", e164_number="+79991234567", monthly_fee_minor=0)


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
    assert catalog.categories[0].name == "1104:10000"  # type+category encoded so attach() can recover them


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
    assert q.monthly_fee_minor == 15000  # 150 RUB -> kopecks
    assert q.setup_fee_minor == 59000
    api.post_non_idempotent.assert_not_awaited()  # quote is read-only — no Lock/Buy, no spend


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
    assert nums[0].monthly_fee_minor == 15000  # 150 RUB -> kopecks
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
    api.post_idempotent.assert_not_awaited()  # GetFree never reached
    api.post_non_idempotent.assert_not_awaited()  # Lock/Buy never reached -> no spend


async def test_attach_buys_when_enabled(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = _api(
        **{
            "v1/GetFree": {"numbers": [{"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590}]},
            "v1/Lock": {"Id": 1001884},
            "v1/Buy": {},
        }
    )
    attached = await _manager(api).attach(_SPEC)
    assert attached.e164_number == "+79300655934"
    assert attached.provider_resource_id == "79300655934"
    assert attached.monthly_fee_minor == 15000  # 150 RUB -> kopecks
    assert attached.setup_fee_minor == 59000
    api.post_non_idempotent.assert_any_await("v1/Buy", {"number_code": 79300655934, "reserve_uid": 1001884})


async def test_attach_unavailable_when_no_free_numbers(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = _api(**{"v1/GetFree": {"numbers": []}})
    with pytest.raises(RentalCategoryUnavailableError):
        await _manager(api).attach(_SPEC)


async def test_attach_buys_the_chosen_number(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = _api(
        **{
            "v1/GetFree": {
                "numbers": [
                    {"number_code": "79300655934", "subscription_fee": 150, "install_fee": 590},
                    {"number_code": "79300655999", "subscription_fee": 990, "install_fee": 990},  # the pick
                ]
            },
            "v1/Lock": {"Id": 1001884},
            "v1/Buy": {},
        }
    )
    spec = RentalAttachSpec(country_code="RU", category_name="1104:10000", region_id="10230", number_code="79300655999")
    attached = await _manager(api).attach(spec)
    assert attached.e164_number == "+79300655999"
    assert attached.monthly_fee_minor == 99000  # the chosen number's price, not the first-free 150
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
        return {}  # v1/Unlock

    api.post_non_idempotent = AsyncMock(side_effect=_non_idem)

    with pytest.raises(NumberManagementError, match="Buy"):
        await _manager(api).attach(_SPEC)
    # The reservation is released instead of held for the full Lock window.
    api.post_non_idempotent.assert_any_await("v1/Unlock", {"number_code": 79300655934, "uid": 1001884})


async def test_attach_buy_error_survives_unlock_failure(monkeypatch):
    monkeypatch.setattr(_PURCHASE_FLAG, True)
    api = MagicMock()
    api.post_idempotent = AsyncMock(return_value={"numbers": [{"number_code": "79300655934"}]})

    async def _non_idem(path, body):
        if path == "v1/Lock":
            return {"Id": 1001884}
        raise NumberManagementError(f"Exolve {path} server error: HTTP 500", status_code=500)  # Buy + Unlock both fail

    api.post_non_idempotent = AsyncMock(side_effect=_non_idem)

    with pytest.raises(NumberManagementError, match="Buy"):
        await _manager(api).attach(_SPEC)


async def test_list_owned_maps_numbers():
    api = _api(**{"customer/v1/GetList": {"numbers": [{"number_name": "79991234567", "subscription_fee": "150"}]}})
    owned = await _manager(api).list_owned()
    assert owned[0].e164_number == "+79991234567"
    assert owned[0].monthly_fee_minor == 15000  # "150" RUB string -> kopecks


async def test_deactivate_releases():
    api = _api(**{"v1/Delete": {}})
    await _manager(api).deactivate(_OWNED)
    api.post_idempotent.assert_awaited()


async def test_deactivate_swallows_404_regardless_of_body():
    api = MagicMock()
    api.post_idempotent = AsyncMock(
        side_effect=NumberManagementError("Exolve v1/Delete client error: HTTP 404 номер не найден", status_code=404)
    )
    await _manager(api).deactivate(_OWNED)  # must NOT raise


async def test_deactivate_reraises_transient_5xx():
    api = MagicMock()
    api.post_idempotent = AsyncMock(
        side_effect=NumberManagementError("Exolve v1/Delete server error: HTTP 503", status_code=503)
    )
    with pytest.raises(NumberManagementError):
        await _manager(api).deactivate(_OWNED)
