import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry


def test_register_and_get(fake_integration_spec_factory, clean_integration_registry):
    spec = fake_integration_spec_factory()
    registry.register(spec)
    assert registry.get(IntegrationProviderEnum.YCLIENTS) is spec
    assert registry.get_or_none(IntegrationProviderEnum.YCLIENTS) is spec


def test_get_or_none_returns_none_for_missing(clean_integration_registry):
    assert registry.get_or_none(IntegrationProviderEnum.AMOCRM) is None


def test_get_raises_keyerror_for_missing(clean_integration_registry):
    with pytest.raises(KeyError):
        registry.get(IntegrationProviderEnum.AMOCRM)


def test_register_idempotent_same_prefix(fake_integration_spec_factory, clean_integration_registry):
    spec = fake_integration_spec_factory()
    registry.register(spec)
    registry.register(spec)
    assert len(registry.all_providers()) == 1


def test_register_conflicting_prefix_raises(fake_integration_spec_factory, clean_integration_registry):
    registry.register(fake_integration_spec_factory(tool_prefix="yclients_"))
    with pytest.raises(RuntimeError):
        registry.register(fake_integration_spec_factory(tool_prefix="other_"))


def test_register_two_providers_same_prefix_raises(fake_integration_spec_factory, clean_integration_registry):
    registry.register(fake_integration_spec_factory(provider=IntegrationProviderEnum.YCLIENTS, tool_prefix="shared_"))
    with pytest.raises(RuntimeError):
        registry.register(
            fake_integration_spec_factory(provider=IntegrationProviderEnum.BITRIX24, tool_prefix="shared_")
        )


def test_find_by_tool_name(fake_integration_spec_factory, clean_integration_registry):
    spec = fake_integration_spec_factory(tool_prefix="yclients_")
    registry.register(spec)
    assert registry.find_by_tool_name("yclients_book_appointment") is spec


def test_find_by_tool_name_returns_none_for_unknown(fake_integration_spec_factory, clean_integration_registry):
    registry.register(fake_integration_spec_factory(tool_prefix="yclients_"))
    assert registry.find_by_tool_name("end_call") is None


def test_all_providers_in_enum_order(fake_integration_spec_factory, clean_integration_registry):
    registry.register(fake_integration_spec_factory(provider=IntegrationProviderEnum.AMOCRM, tool_prefix="amocrm_"))
    registry.register(fake_integration_spec_factory(provider=IntegrationProviderEnum.YCLIENTS, tool_prefix="yclients_"))
    listed = [s.provider for s in registry.all_providers()]
    assert listed == [IntegrationProviderEnum.YCLIENTS, IntegrationProviderEnum.AMOCRM]
