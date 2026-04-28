import logging
from dataclasses import dataclass
from functools import cache
from typing import Any

import orjson
from cryptography.fernet import Fernet, MultiFernet

from src.config import CONFIG

logger = logging.getLogger(__name__)


class IntegrationCryptoError(Exception):
    pass


def _normalize_fernet_key(value: str) -> bytes:
    """Accept a urlsafe-base64 Fernet key with *or without* ``=`` padding.

    The project-wide convention for stored secret material is urlsafe-base64
    *without* padding — the 43-char form that ``secrets.token_urlsafe(32)``
    emits. Fernet strictly requires the padded (44-char) form, which clashes
    with helm's ``--set key=value`` syntax (value containing ``=`` needs an
    escape dance) and differs from every other 32-byte key in the repo.

    Re-padding on load unifies storage: ``helm/secrets-*.yaml`` and Makefile
    ``--set`` arguments both carry the clean 43-char form, and the backend
    tolerates both shapes without surprise.
    """
    s = value.strip()
    padded = s + "=" * (-len(s) % 4)
    return padded.encode()


@dataclass(frozen=True)
class _KeyEntry:
    version: int
    fernet: Fernet


class IntegrationCrypto:
    def __init__(self, keys: list[tuple[int, str]], current_version: int) -> None:
        if not keys:
            raise IntegrationCryptoError("at least one encryption key is required")
        if current_version not in {v for v, _ in keys}:
            raise IntegrationCryptoError(
                f"current encryption version {current_version} not present in loaded keys "
                f"({sorted(v for v, _ in keys)!r})"
            )

        self._entries: dict[int, _KeyEntry] = {}
        for version, raw in keys:
            try:
                self._entries[version] = _KeyEntry(version=version, fernet=Fernet(_normalize_fernet_key(raw)))
            except (ValueError, TypeError) as exc:
                raise IntegrationCryptoError(f"encryption key v{version} is not a valid Fernet key") from exc

        # MultiFernet probes keys in order; put current first so freshly written rows short-circuit,
        # then others in descending version order (newer keys tried before older).
        ordered = sorted(self._entries.values(), key=lambda e: e.version == current_version, reverse=True)
        ordered.sort(key=lambda e: -e.version if e.version != current_version else -10_000)
        self._multi = MultiFernet([e.fernet for e in ordered])
        self._current_version = current_version

    @property
    def current_version(self) -> int:
        return self._current_version

    @property
    def known_versions(self) -> tuple[int, ...]:
        return tuple(sorted(self._entries))

    def encrypt(self, plaintext: dict[str, Any]) -> tuple[bytes, int]:
        if not isinstance(plaintext, dict):
            raise IntegrationCryptoError("plaintext must be a dict")
        payload = orjson.dumps(plaintext)
        return self._multi.encrypt(payload), self._current_version

    def decrypt(self, ciphertext: bytes, version: int | None = None) -> dict[str, Any]:
        # `version` is informational — MultiFernet probes every key so old-sealed rows still decrypt.
        if version is not None and version not in self._entries:
            logger.warning(
                "integration_crypto: row claims version %s but only %s are loaded; "
                "MultiFernet will still try every key",
                version,
                self.known_versions,
            )
        payload = self._multi.decrypt(ciphertext)
        return orjson.loads(payload)

    def encrypt_string(self, plaintext: str) -> tuple[bytes, int]:
        # Wraps single-string payloads (payment tokens) so ciphertext format matches dict credentials —
        # one encoder, one key-rotation story, one audit surface.
        if not isinstance(plaintext, str):
            raise IntegrationCryptoError("plaintext must be a string")
        return self.encrypt({"_": plaintext})

    def decrypt_string(self, ciphertext: bytes, version: int | None = None) -> str:
        payload = self.decrypt(ciphertext, version=version)
        value = payload.get("_")
        if not isinstance(value, str):
            raise IntegrationCryptoError("decrypted payload is not a single-string envelope")
        return value


def _load_keys_from_config() -> list[tuple[int, str]]:
    """Load Fernet keys from config.

    Only two slots exist — V1 (required) and V2 (optional, for rotation).
    Zero-downtime rotation uses both: set V2, bump
    ``INTEGRATION_ENCRYPTION_CURRENT_VERSION`` to 2; existing V1-encrypted
    rows still decrypt via ``MultiFernet`` until a one-off re-encrypt pass
    drops V1. Adding V3+ would be a deliberate schema decision, not a
    for-loop afterthought.
    """
    keys: list[tuple[int, str]] = []
    if CONFIG.INTEGRATION_ENCRYPTION_KEY_V1:
        keys.append((1, CONFIG.INTEGRATION_ENCRYPTION_KEY_V1))
    if CONFIG.INTEGRATION_ENCRYPTION_KEY_V2:
        keys.append((2, CONFIG.INTEGRATION_ENCRYPTION_KEY_V2))
    return keys


@cache
def get_default_crypto() -> IntegrationCrypto:
    keys = _load_keys_from_config()
    if not keys:
        raise IntegrationCryptoError(
            "INTEGRATION_ENCRYPTION_KEY_V1 is required; set it to a urlsafe-base64 32-byte key "
            "(43 chars without padding, or 44 with ``=``)"
        )
    return IntegrationCrypto(keys=keys, current_version=CONFIG.INTEGRATION_ENCRYPTION_CURRENT_VERSION)
