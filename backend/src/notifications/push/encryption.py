import base64
import os
import struct

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECORD_SIZE = 4096
SALT_BYTES = 16
PADDING_DELIMITER = b"\x02"
KEY_INFO_PREFIX = b"WebPush: info\x00"
CEK_INFO = b"Content-Encoding: aes128gcm\x00"
NONCE_INFO = b"Content-Encoding: nonce\x00"


def b64url_decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded)


def _uncompressed(public_key: ec.EllipticCurvePublicKey) -> bytes:
    return public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def content_keys(
    shared_secret: bytes,
    auth_secret: bytes,
    receiver_public: bytes,
    sender_public: bytes,
    salt: bytes,
) -> tuple[bytes, bytes]:
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=KEY_INFO_PREFIX + receiver_public + sender_public,
    ).derive(shared_secret)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=CEK_INFO).derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=NONCE_INFO).derive(ikm)
    return cek, nonce


def encrypt_for_subscription(p256dh: str, auth: str, plaintext: bytes) -> bytes:
    receiver_public_raw = b64url_decode(p256dh)
    auth_secret = b64url_decode(auth)
    receiver_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_public_raw)
    sender_private = ec.generate_private_key(ec.SECP256R1())
    sender_public_raw = _uncompressed(sender_private.public_key())
    shared_secret = sender_private.exchange(ec.ECDH(), receiver_public)
    salt = os.urandom(SALT_BYTES)
    cek, nonce = content_keys(shared_secret, auth_secret, receiver_public_raw, sender_public_raw, salt)
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + PADDING_DELIMITER, None)
    header = salt + struct.pack("!I", RECORD_SIZE) + bytes([len(sender_public_raw)]) + sender_public_raw
    return header + ciphertext


def decrypt_as_receiver(receiver_private: ec.EllipticCurvePrivateKey, auth: str, body: bytes) -> bytes:
    salt = body[:SALT_BYTES]
    key_length = body[SALT_BYTES + 4]
    sender_public_raw = body[SALT_BYTES + 5 : SALT_BYTES + 5 + key_length]
    ciphertext = body[SALT_BYTES + 5 + key_length :]
    sender_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_public_raw)
    shared_secret = receiver_private.exchange(ec.ECDH(), sender_public)
    receiver_public_raw = _uncompressed(receiver_private.public_key())
    cek, nonce = content_keys(shared_secret, b64url_decode(auth), receiver_public_raw, sender_public_raw, salt)
    padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    return padded.rstrip(b"\x00")[:-1]
