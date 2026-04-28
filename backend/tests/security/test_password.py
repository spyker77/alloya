from src.security.password import get_password_hash, needs_rehash, verify_password


def test_hash_password():
    password = "mysecretpassword"

    hashed = get_password_hash(password)

    assert hashed != password
    assert len(hashed) > 50
    assert hashed.startswith("$argon2")


def test_hashing_same_password_produces_different_hashes():
    password = "mysecretpassword"

    hash1 = get_password_hash(password)
    hash2 = get_password_hash(password)

    assert hash1 != hash2
    assert verify_password(password, hash1) is True
    assert verify_password(password, hash2) is True


def test_verify_password_correct():
    password = "mysecretpassword"
    hashed = get_password_hash(password)

    assert verify_password(password, hashed) is True


def test_verify_password_incorrect():
    password = "mysecretpassword"
    hashed = get_password_hash(password)

    assert verify_password("wrongpassword", hashed) is False


def test_verify_password_invalid_hash():
    assert verify_password("password", "invalid_hash_format") is False


def test_needs_rehash():
    password = "mysecretpassword"
    hashed = get_password_hash(password)

    assert needs_rehash(hashed) is False
