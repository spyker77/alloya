from src.enums.integration import IntegrationProviderEnum
from src.integrations.amocrm.provider import SPEC as _AMOCRM
from src.integrations.base import ProviderSpec
from src.integrations.bitrix24.provider import SPEC as _BITRIX24
from src.integrations.bnovo.provider import SPEC as _BNOVO
from src.integrations.iiko.provider import SPEC as _IIKO
from src.integrations.retailcrm.provider import SPEC as _RETAILCRM
from src.integrations.yclients.provider import SPEC as _YCLIENTS

_PROVIDERS: dict[IntegrationProviderEnum, ProviderSpec] = {}
_TOOL_PREFIXES: dict[str, IntegrationProviderEnum] = {}


def register(spec: ProviderSpec) -> None:
    existing = _PROVIDERS.get(spec.provider)
    if existing is not None:
        if existing.tool_prefix != spec.tool_prefix:
            raise RuntimeError(
                f"Provider {spec.provider.value} re-registered with conflicting tool_prefix "
                f"({existing.tool_prefix!r} vs {spec.tool_prefix!r})"
            )
        return

    if spec.tool_prefix in _TOOL_PREFIXES and _TOOL_PREFIXES[spec.tool_prefix] != spec.provider:
        owner = _TOOL_PREFIXES[spec.tool_prefix]
        raise RuntimeError(
            f"tool_prefix {spec.tool_prefix!r} already used by provider {owner.value}; "
            f"cannot register {spec.provider.value}"
        )

    _PROVIDERS[spec.provider] = spec
    _TOOL_PREFIXES[spec.tool_prefix] = spec.provider


def get(provider: IntegrationProviderEnum) -> ProviderSpec:
    return _PROVIDERS[provider]


def get_or_none(provider: IntegrationProviderEnum) -> ProviderSpec | None:
    return _PROVIDERS.get(provider)


def all_providers() -> list[ProviderSpec]:
    return [_PROVIDERS[p] for p in IntegrationProviderEnum if p in _PROVIDERS]


def find_by_tool_name(tool_name: str) -> ProviderSpec | None:
    for prefix, provider in _TOOL_PREFIXES.items():
        if tool_name.startswith(prefix):
            return _PROVIDERS[provider]
    return None


for _spec in (_AMOCRM, _BITRIX24, _BNOVO, _IIKO, _RETAILCRM, _YCLIENTS):
    register(_spec)
