import hashlib
import hmac

SIGNATURE_HEADER = "X-Alloya-Signature"
TIMESTAMP_HEADER = "X-Alloya-Timestamp"
SIGNATURE_TOLERANCE_SECONDS = 300


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
