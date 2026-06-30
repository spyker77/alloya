import base64
import logging
import os
from dataclasses import dataclass
from functools import cache
from typing import Any

import orjson
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.config import CONFIG

logger = logging.getLogger(__name__)

NONCE_LEN = 12


class IntegrationCryptoError(Exception):
    pass


def _aes_key(value: str) -> bytes:
    # Keys are configured as urlsafe-base64 32-byte secrets; decode to the raw 32 bytes AES-256 needs.
    s = value.strip()
    raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    if len(raw) != 32:
        raise IntegrationCryptoError("encryption key must decode to 32 bytes")
    return raw


@dataclass(frozen=True)
class _KeyEntry:
    version: int
    aesgcm: AESGCM


class IntegrationCrypto:
    def __init__(self, keys: list[tuple[int, str]], current_version: int) -> None:
        if not keys:
            raise IntegrationCryptoError("at least one encryption key is required")
        if current_version not in {v for v, _ in keys}:
            raise IntegrationCryptoError(
                f"current encryption version {current_version} not present in loaded keys "
                f"({sorted(v for v, _ in keys)!r})"
            )
        try:
            self._entries = {v: _KeyEntry(v, AESGCM(_aes_key(raw))) for v, raw in keys}
        except (ValueError, TypeError) as e:
            raise IntegrationCryptoError("an encryption key is not valid") from e
        self._current = self._entries[current_version]
        self._current_version = current_version

    @property
    def current_version(self) -> int:
        return self._current_version

    def encrypt(self, plaintext: dict[str, Any]) -> tuple[bytes, int]:
        if not isinstance(plaintext, dict):
            raise IntegrationCryptoError("plaintext must be a dict")
        nonce = os.urandom(NONCE_LEN)
        token = nonce + self._current.aesgcm.encrypt(nonce, orjson.dumps(plaintext), None)
        return token, self._current_version

    def decrypt(self, ciphertext: bytes, version: int | None = None) -> dict[str, Any]:
        nonce, body = ciphertext[:NONCE_LEN], ciphertext[NONCE_LEN:]
        order = ([version] if version in self._entries else []) + [
            v for v in sorted(self._entries, reverse=True) if v != version
        ]
        for v in order:
            try:
                return orjson.loads(self._entries[v].aesgcm.decrypt(nonce, body, None))
            except InvalidTag:
                continue
        raise IntegrationCryptoError("decryption failed for every known key")

    def encrypt_string(self, plaintext: str) -> tuple[bytes, int]:
        # Wraps single-string payloads (payment tokens) so ciphertext format matches dict credentials —
        # one encoder, one key-rotation story, one audit surface.
        if not isinstance(plaintext, str):
            raise IntegrationCryptoError("plaintext must be a string")
        return self.encrypt({"_": plaintext})

    def decrypt_string(self, ciphertext: bytes, version: int | None = None) -> str:
        value = self.decrypt(ciphertext, version=version).get("_")
        if not isinstance(value, str):
            raise IntegrationCryptoError("decrypted payload is not a single-string envelope")
        return value


def _load_keys_from_config() -> list[tuple[int, str]]:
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
