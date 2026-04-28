import pytest
from cryptography.fernet import Fernet, InvalidToken

from src.integrations.crypto import (
    IntegrationCrypto,
    IntegrationCryptoError,
    get_default_crypto,
)


def test_encrypt_decrypt_round_trip():
    crypto = IntegrationCrypto(
        keys=[(1, Fernet.generate_key().decode())],
        current_version=1,
    )
    plaintext = {"token": "very-secret", "scope": "read"}
    ciphertext, version = crypto.encrypt(plaintext)
    assert version == 1
    assert isinstance(ciphertext, bytes)
    assert ciphertext != b""
    decrypted = crypto.decrypt(ciphertext, version=1)
    assert decrypted == plaintext


def test_encrypt_rejects_non_dict_plaintext():
    crypto = IntegrationCrypto(
        keys=[(1, Fernet.generate_key().decode())],
        current_version=1,
    )
    with pytest.raises(IntegrationCryptoError):
        crypto.encrypt("not-a-dict")  # type: ignore[arg-type]


def test_old_ciphertext_decrypts_after_rotation():
    key_v1 = Fernet.generate_key().decode()
    key_v2 = Fernet.generate_key().decode()

    crypto_v1 = IntegrationCrypto(keys=[(1, key_v1)], current_version=1)
    ciphertext, version = crypto_v1.encrypt({"token": "old-token"})
    assert version == 1

    crypto_rotated = IntegrationCrypto(
        keys=[(1, key_v1), (2, key_v2)],
        current_version=2,
    )
    decrypted = crypto_rotated.decrypt(ciphertext, version=1)
    assert decrypted == {"token": "old-token"}

    # New writes should now use v2.
    new_ciphertext, new_version = crypto_rotated.encrypt({"token": "new-token"})
    assert new_version == 2
    assert crypto_rotated.decrypt(new_ciphertext, version=2) == {"token": "new-token"}


def test_decrypt_with_unknown_version_still_tries(caplog):
    key_v1 = Fernet.generate_key().decode()
    crypto = IntegrationCrypto(keys=[(1, key_v1)], current_version=1)
    ciphertext, _ = crypto.encrypt({"a": 1})
    with caplog.at_level("WARNING"):
        decrypted = crypto.decrypt(ciphertext, version=99)
    assert decrypted == {"a": 1}
    assert any("only" in r.message for r in caplog.records)


def test_decrypt_garbage_raises_invalid_token():
    crypto = IntegrationCrypto(
        keys=[(1, Fernet.generate_key().decode())],
        current_version=1,
    )
    with pytest.raises(InvalidToken):
        crypto.decrypt(b"definitely-not-a-fernet-token", version=1)


def test_constructor_rejects_empty_keys():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(keys=[], current_version=1)


def test_constructor_rejects_unknown_current_version():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(
            keys=[(1, Fernet.generate_key().decode())],
            current_version=2,
        )


def test_constructor_rejects_invalid_key_format():
    with pytest.raises(IntegrationCryptoError):
        IntegrationCrypto(keys=[(1, "not-a-real-fernet-key")], current_version=1)


def test_get_default_crypto_uses_config(monkeypatch):
    fresh_key = Fernet.generate_key().decode()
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


def test_constructor_accepts_fernet_key_without_padding():
    # ``Fernet.generate_key()`` yields the 44-char padded form. Strip the
    # trailing ``=`` so storage matches the project's ``token_urlsafe(32)``
    # convention and helm ``--set`` arguments carry no special characters.
    padded = Fernet.generate_key().decode()
    assert padded.endswith("=")
    unpadded = padded.rstrip("=")
    assert len(unpadded) == 43  # 32 bytes → 43 chars urlsafe-b64 without padding

    crypto = IntegrationCrypto(keys=[(1, unpadded)], current_version=1)
    ciphertext, _ = crypto.encrypt({"token": "value"})
    # Round-trip proves the loader re-padded correctly before Fernet saw it.
    assert crypto.decrypt(ciphertext) == {"token": "value"}


def test_constructor_accepts_fernet_key_with_padding_unchanged():
    # The padded form must keep working — key rotation isn't a ceremony.
    padded = Fernet.generate_key().decode()
    crypto = IntegrationCrypto(keys=[(1, padded)], current_version=1)
    ciphertext, _ = crypto.encrypt({"token": "value"})
    assert crypto.decrypt(ciphertext) == {"token": "value"}


def test_padded_and_unpadded_forms_decrypt_each_other():
    # Same 32-byte key, written with and without ``=`` padding, must produce
    # interchangeable Fernet instances — proves the normalisation is a
    # shape fix, not a new key.
    padded = Fernet.generate_key().decode()
    unpadded = padded.rstrip("=")

    crypto_padded = IntegrationCrypto(keys=[(1, padded)], current_version=1)
    crypto_unpadded = IntegrationCrypto(keys=[(1, unpadded)], current_version=1)

    ciphertext, _ = crypto_padded.encrypt({"payload": "x"})
    assert crypto_unpadded.decrypt(ciphertext) == {"payload": "x"}
