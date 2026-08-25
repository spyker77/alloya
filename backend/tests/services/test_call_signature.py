from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from src.enums.telephony import CallSignatureStatusEnum, CallSignatureTypeEnum
from src.infrastructure.numbers.exolve_api import BRANDED_CALL_BASE_URL
from src.infrastructure.numbers.exolve_branded_call import CallSignature, ExolveBrandedCallApi, _parse
from src.services.call_signature import (
    _cache_key,
    _cache_load,
    _cache_store,
    get_platform_call_signature,
    pick_display_signature,
)


def _ok_response(body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b"{}"
    resp.json = MagicMock(return_value=body)
    return resp


LIVE_ROW = {
    "id": 500323,
    "application_uuid": "",
    "customer_id": 165454,
    "label": "IP Bachilo V.V.: torgovlya",
    "type": 1,
    "status": 2,
    "mav": True,
    "activation_date": "2026-07-01T15:24:37.885Z",
    "created_at": "2026-06-15T15:13:18.847587Z",
}


def _signature(**overrides) -> CallSignature:
    base = {
        "resource_id": 1,
        "label": "аллоя: услуги связи",
        "type": CallSignatureTypeEnum.BASIC,
        "status": CallSignatureStatusEnum.ACTIVE,
        "mass_authorized": True,
        "activated_at": None,
    }
    return CallSignature(**{**base, **overrides})


def test_a_live_exolve_row_parses_into_a_signature():
    parsed = _parse(LIVE_ROW)

    assert parsed == CallSignature(
        resource_id=500323,
        label="IP Bachilo V.V.: torgovlya",
        type=CallSignatureTypeEnum.BASIC,
        status=CallSignatureStatusEnum.ACTIVE,
        mass_authorized=True,
        activated_at=datetime(2026, 7, 1, 15, 24, 37, 885000, tzinfo=UTC),
    )


def test_the_documented_resource_id_spelling_parses_too():
    row = {**LIVE_ROW}
    row["resource_id"] = row.pop("id")

    assert _parse(row).resource_id == 500323


def test_a_malformed_row_never_takes_down_the_whole_list():
    assert _parse("not a row") is None
    assert _parse({**LIVE_ROW, "activation_date": 1234}) is not None  # a number, not a string


def test_a_row_missing_its_identity_is_skipped_rather_than_guessed():
    assert _parse({**LIVE_ROW, "id": None, "resource_id": None}) is None
    assert _parse({**LIVE_ROW, "label": "  "}) is None
    assert _parse({**LIVE_ROW, "status": 7}) is None  # a status we have no meaning for


def test_an_unparseable_activation_date_does_not_lose_the_signature():
    parsed = _parse({**LIVE_ROW, "activation_date": "не дата"})

    assert parsed is not None
    assert parsed.activated_at is None


def test_the_brand_signature_wins_over_the_basic_one():
    basic = _signature(resource_id=1, type=CallSignatureTypeEnum.BASIC)
    extended = _signature(resource_id=2, type=CallSignatureTypeEnum.EXTENDED)

    assert pick_display_signature([basic, extended]) is extended


def test_an_active_signature_wins_over_one_still_under_review():
    pending_brand = _signature(
        resource_id=1,
        type=CallSignatureTypeEnum.EXTENDED,
        status=CallSignatureStatusEnum.PENDING,
    )
    active_basic = _signature(resource_id=2, type=CallSignatureTypeEnum.BASIC)

    assert pick_display_signature([pending_brand, active_basic]) is active_basic


def test_no_signatures_means_none():
    assert pick_display_signature([]) is None


async def test_a_provider_outage_leaves_the_page_without_a_signature_instead_of_failing():
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=None)),
        patch("src.services.call_signature.get_branded_call_api") as api,
    ):
        api.return_value.list_signatures = AsyncMock(side_effect=RuntimeError("Exolve down"))

        assert await get_platform_call_signature("RU") is None


async def test_the_feature_flag_keeps_the_signature_out_of_the_product():
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", False),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=_signature())),
        patch("src.services.call_signature.get_branded_call_api") as api,
    ):
        assert await get_platform_call_signature("RU") is None

    api.assert_not_called()


async def test_enabling_the_flag_serves_the_signature():
    cached = _signature()
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=cached)),
    ):
        assert await get_platform_call_signature("RU") is cached


async def test_a_cached_signature_never_calls_the_provider():
    cached = _signature()
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=cached)),
        patch("src.services.call_signature.get_branded_call_api") as api,
    ):
        api.return_value.list_signatures = AsyncMock()
        result = await get_platform_call_signature("RU")

    assert result is cached
    api.return_value.list_signatures.assert_not_awaited()  # a cache hit costs no upstream call


async def test_the_wire_contract_is_the_documented_endpoint_and_envelope():
    api = ExolveBrandedCallApi(MagicMock())
    api._api = MagicMock()
    api._api.post_idempotent = AsyncMock(return_value={"branded_calls": [LIVE_ROW]})

    signatures = await api.list_signatures()

    api._api.post_idempotent.assert_awaited_once_with("v1/GetList", {})
    assert [s.resource_id for s in signatures] == [500323]


async def test_an_empty_envelope_yields_no_signatures():
    api = ExolveBrandedCallApi(MagicMock())
    api._api = MagicMock()
    api._api.post_idempotent = AsyncMock(return_value={})

    assert await api.list_signatures() == []


async def test_the_branded_call_client_targets_the_branded_call_service():
    http = MagicMock()
    http.post = AsyncMock(return_value=_ok_response({"branded_calls": []}))

    await ExolveBrandedCallApi(http).list_signatures()

    assert http.post.await_args.args[0] == f"{BRANDED_CALL_BASE_URL}/v1/GetList"


async def test_a_fetched_signature_is_served_and_cached_for_the_next_reader():
    stored: dict[str, bytes] = {}

    async def fake_store(country_code, signature):
        stored["payload"] = signature

    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=None)),
        patch("src.services.call_signature._cache_store", side_effect=fake_store) as store,
        patch("src.services.call_signature.get_branded_call_api") as api,
    ):
        api.return_value.list_signatures = AsyncMock(return_value=[_signature(label="аллоя: связь")])
        result = await get_platform_call_signature("RU")

    assert result.label == "аллоя: связь"
    store.assert_awaited_once()
    assert stored["payload"].label == "аллоя: связь"


async def test_nothing_is_cached_when_the_operator_assigned_no_signature():
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=None)),
        patch("src.services.call_signature._cache_store") as store,
        patch("src.services.call_signature.get_branded_call_api") as api,
    ):
        api.return_value.list_signatures = AsyncMock(return_value=[])

        assert await get_platform_call_signature("RU") is None

    store.assert_not_awaited()


async def test_what_the_cache_stores_is_what_it_loads_back():
    written: dict[str, bytes] = {}

    class FakeRedis:
        async def set(self, key, payload, ex):
            written[key] = payload

        async def get(self, key):
            return written.get(key)

    @asynccontextmanager
    async def fake_context():
        yield FakeRedis()

    original = _signature(activated_at=datetime(2026, 7, 1, 15, 24, 37, tzinfo=UTC))
    with patch("src.services.call_signature.redis_context", fake_context):
        await _cache_store("RU", original)
        restored = await _cache_load("RU")

    assert restored == original


async def test_a_country_without_a_marking_programme_shows_no_signature():
    with (
        patch("src.services.call_signature.CONFIG.CALL_SIGNATURE_ENABLED", True),
        patch("src.services.call_signature._cache_load", AsyncMock(return_value=_signature())) as load,
    ):
        assert await get_platform_call_signature("BY") is None
        assert await get_platform_call_signature("KZ") is None

    load.assert_not_awaited()


async def test_each_country_caches_under_its_own_key():
    assert _cache_key("RU") != _cache_key("BY")
    assert _cache_key("ru") == _cache_key("RU")
