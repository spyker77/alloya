import base64
import hashlib
import hmac

SIGNATURE_HEADER = "X-Alloya-Signature"
TIMESTAMP_HEADER = "X-Alloya-Timestamp"
SIGNATURE_TOLERANCE_SECONDS = 300

STANDARD_ID_HEADER = "webhook-id"
STANDARD_TIMESTAMP_HEADER = "webhook-timestamp"
STANDARD_SIGNATURE_HEADER = "webhook-signature"
STANDARD_SECRET_PREFIX = "whsec_"
STANDARD_SIGNATURE_PREFIX = "v1,"


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def standard_key(secret: str) -> bytes:
    if secret.startswith(STANDARD_SECRET_PREFIX):
        return base64.b64decode(secret.removeprefix(STANDARD_SECRET_PREFIX))
    return secret.encode("utf-8")


def standard_signature(secret: str, event_id: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(standard_key(secret), f"{event_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return STANDARD_SIGNATURE_PREFIX + base64.b64encode(digest).decode()
