import base64
import os

import pytest

from src.integrations.crypto import (
    IntegrationCrypto,
    IntegrationCryptoError,
    get_default_crypto,
)


def _key() -> str:
    # urlsafe-base64 32-byte key — the config format; the crypto decodes it to the raw AES-256 key.
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def test_encrypt_decrypt_round_trip():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    plaintext = {"token": "very-secret", "scope": "read"}
    ciphertext, version = crypto.encrypt(plaintext)
    assert version == 1
    assert isinstance(ciphertext, bytes) and ciphertext != b""
    assert crypto.decrypt(ciphertext, version=1) == plaintext


def test_nonce_is_random_per_encrypt():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    a, _ = crypto.encrypt({"x": 1})
    b, _ = crypto.encrypt({"x": 1})
    assert a != b  # fresh nonce each call → distinct ciphertext for identical plaintext (GCM safety)


def test_encrypt_rejects_non_dict_plaintext():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    with pytest.raises(IntegrationCryptoError):
        crypto.encrypt("not-a-dict")


def test_old_ciphertext_decrypts_after_rotation():
    key_v1, key_v2 = _key(), _key()
    crypto_v1 = IntegrationCrypto(keys=[(1, key_v1)], current_version=1)
    ciphertext, version = crypto_v1.encrypt({"token": "old-token"})
    assert version == 1

    crypto_rotated = IntegrationCrypto(keys=[(1, key_v1), (2, key_v2)], current_version=2)
    assert crypto_rotated.decrypt(ciphertext, version=1) == {"token": "old-token"}

    new_ciphertext, new_version = crypto_rotated.encrypt({"token": "new-token"})
    assert new_version == 2
    assert crypto_rotated.decrypt(new_ciphertext, version=2) == {"token": "new-token"}


def test_decrypt_with_unknown_version_still_tries():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    ciphertext, _ = crypto.encrypt({"a": 1})
    assert crypto.decrypt(ciphertext, version=99) == {"a": 1}  # version is a hint; falls back to trying all


def test_decrypt_garbage_raises():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    with pytest.raises(IntegrationCryptoError):
        crypto.decrypt(b"definitely-not-a-valid-token", version=1)


def test_decrypt_wrong_key_raises():
    sealed, _ = IntegrationCrypto(keys=[(1, _key())], current_version=1).encrypt({"a": 1})
    other = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    with pytest.raises(IntegrationCryptoError):
        other.decrypt(sealed, version=1)


def test_constructor_rejects_empty_keys():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(keys=[], current_version=1)


def test_constructor_rejects_unknown_current_version():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(keys=[(1, _key())], current_version=2)


def test_constructor_rejects_invalid_key_format():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(keys=[(1, "not-a-real-key")], current_version=1)


def test_string_envelope_round_trip():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    ciphertext, _ = crypto.encrypt_string("provider-token-123")
    assert crypto.decrypt_string(ciphertext) == "provider-token-123"


def test_decrypt_string_rejects_non_string_envelope():
    crypto = IntegrationCrypto(keys=[(1, _key())], current_version=1)
    ciphertext, _ = crypto.encrypt({"not_underscore": "x"})
    with pytest.raises(IntegrationCryptoError):
        crypto.decrypt_string(ciphertext)


def test_constructor_accepts_key_without_padding():
    padded = _key()
    assert padded.endswith("=")
    unpadded = padded.rstrip("=")
    assert len(unpadded) == 43  # 32 bytes → 43 chars urlsafe-b64 without padding

    crypto = IntegrationCrypto(keys=[(1, unpadded)], current_version=1)
    ciphertext, _ = crypto.encrypt({"token": "value"})
    assert crypto.decrypt(ciphertext) == {"token": "value"}


def test_padded_and_unpadded_forms_decrypt_each_other():
    padded = _key()
    unpadded = padded.rstrip("=")

    crypto_padded = IntegrationCrypto(keys=[(1, padded)], current_version=1)
    crypto_unpadded = IntegrationCrypto(keys=[(1, unpadded)], current_version=1)

    ciphertext, _ = crypto_padded.encrypt({"payload": "x"})
    assert crypto_unpadded.decrypt(ciphertext) == {"payload": "x"}


def test_get_default_crypto_uses_config(monkeypatch):
    fresh_key = _key()
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V1", fresh_key)
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V2", "")
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_CURRENT_VERSION", 1)
    get_default_crypto.cache_clear()

    crypto = get_default_crypto()
    assert crypto.current_version == 1
    payload = {"hello": "world"}
    ciphertext, _ = crypto.encrypt(payload)
    assert crypto.decrypt(ciphertext) == payload


def test_get_default_crypto_raises_without_keys(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V1", "")
    monkeypatch.setattr("src.config.CONFIG.INTEGRATION_ENCRYPTION_KEY_V2", "")
    get_default_crypto.cache_clear()

    with pytest.raises(IntegrationCryptoError):
        get_default_crypto()
