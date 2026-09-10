from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from src.ai.tool_definitions import ToolDefinition
from src.enums.integration import (
    IntegrationAuthFieldKindEnum,
    IntegrationAuthTypeEnum,
    IntegrationOutcomeStatusEnum,
    IntegrationProviderEnum,
)
from src.enums.telephony import CallDirectionEnum

VENDOR_TIMEOUT_SECONDS = 8.0


def parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None


@dataclass(frozen=True)
class AuthField:
    key: str
    label_i18n_key: str
    kind: IntegrationAuthFieldKindEnum = IntegrationAuthFieldKindEnum.TEXT
    placeholder: str = ""
    help_i18n_key: str | None = None
    required: bool = True


@dataclass(frozen=True)
class AuthMethod:
    type: IntegrationAuthTypeEnum
    fields: tuple[AuthField, ...]


@dataclass(frozen=True)
class ConnectResult:
    external_account_id: str
    external_account_name: str | None = None
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketplaceInstall:
    external_account_id: str
    external_account_name: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    credentials: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IntegrationContext:
    workspace_id: UUID
    connection_id: UUID
    provider: IntegrationProviderEnum
    display_name: str
    config: dict[str, Any]
    credentials: dict[str, Any]
    direction: CallDirectionEnum | None


@dataclass(frozen=True)
class IntegrationOutcome:
    text: str
    status: IntegrationOutcomeStatusEnum
    external_ref: str | None = None
    readback_missing: tuple[str, ...] = ()

    @property
    def wrote(self) -> bool:
        return self.status in (IntegrationOutcomeStatusEnum.CONFIRMED, IntegrationOutcomeStatusEnum.ACCEPTED)

    @property
    def failed(self) -> bool:
        return self.status in (IntegrationOutcomeStatusEnum.DECLINED, IntegrationOutcomeStatusEnum.UNKNOWN)

    @property
    def action_blocked(self) -> bool:
        return self.status == IntegrationOutcomeStatusEnum.BLOCKED

    @classmethod
    def read(cls, text: str) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.READ)

    @classmethod
    def readback_required(cls, text: str, missing: tuple[str, ...]) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.READBACK_REQUIRED, readback_missing=missing)

    @classmethod
    def written(cls, text: str, external_ref: str | None = None) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.CONFIRMED, external_ref=external_ref)

    @classmethod
    def accepted(cls, text: str, external_ref: str | None = None) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.ACCEPTED, external_ref=external_ref)

    @classmethod
    def unknown(cls, text: str, external_ref: str | None = None) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.UNKNOWN, external_ref=external_ref)

    @classmethod
    def declined(cls, text: str) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.DECLINED)

    @classmethod
    def blocked(cls, text: str) -> IntegrationOutcome:
        return cls(text=text, status=IntegrationOutcomeStatusEnum.BLOCKED)


Validator = Callable[[dict[str, Any]], Awaitable[ConnectResult]]
Executor = Callable[[IntegrationContext, str, dict[str, Any]], Awaitable[IntegrationOutcome]]
MarketplaceInstaller = Callable[[dict[str, Any]], Awaitable[MarketplaceInstall]]
MarketplaceUninstaller = Callable[[IntegrationContext], Awaitable[None]]


@dataclass(frozen=True)
class ProviderSpec:
    provider: IntegrationProviderEnum
    name_i18n_key: str
    description_i18n_key: str
    auth_method: AuthMethod
    tool_prefix: str
    tools: tuple[ToolDefinition, ...]
    validator: Validator
    executor: Executor
    ready: bool
    marketplace_listing_url: str | None = None
    marketplace_installer: MarketplaceInstaller | None = None
    marketplace_uninstaller: MarketplaceUninstaller | None = None


class IntegrationError(Exception):
    pass


class IntegrationAuthError(IntegrationError):
    pass


class IntegrationBusinessError(IntegrationError):
    pass


class IntegrationRateLimitError(IntegrationError):
    def __init__(self, message: str = "rate limited", retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class IntegrationConfigError(IntegrationError):
    pass


class IntegrationTransientError(IntegrationError):
    pass


class IntegrationOutcomeUnknownError(IntegrationTransientError):
    pass


def positive_vendor_id(value: Any) -> int | None:
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        number = int(value)
        return number if number > 0 else None
    return None


def require_write_receipt_id(value: Any, vendor: str) -> int:
    receipt_id = positive_vendor_id(value)
    if receipt_id is None:
        raise IntegrationOutcomeUnknownError(f"{vendor} write returned no valid record id")
    return receipt_id


def phone_identity_digits(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone)
    if not phone.lstrip().startswith("+") and len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


class IntegrationNotFoundError(IntegrationError):
    pass


HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")


def vendor_host(raw: str, allowed_tlds: tuple[str, ...], vendor: str) -> tuple[str, str]:
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        raise IntegrationConfigError(f"{vendor} subdomain is required")
    if not HOSTNAME_RE.match(cleaned):
        raise IntegrationConfigError(f"{vendor} subdomain must be a plain host name")
    if "." not in cleaned:
        return f"{cleaned}.{allowed_tlds[0]}", cleaned
    if not any(cleaned.endswith(f".{tld}") for tld in allowed_tlds):
        raise IntegrationConfigError(f"{vendor} host must end with {' or '.join(allowed_tlds)}")
    return cleaned, cleaned.split(".", 1)[0]
