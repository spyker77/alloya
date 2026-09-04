import secrets
from pathlib import Path

from fastapi import Request

DRAIN_TOKEN_HEADER = "X-Drain-Token"
DRAIN_TOKEN_PATH = Path("/tmp/alloya-drain-token")


def issue_drain_token(path: Path = DRAIN_TOKEN_PATH) -> str:
    token = secrets.token_urlsafe(32)
    path.write_text(token)
    path.chmod(0o600)
    return token


def presents_drain_token(request: Request) -> bool:
    token = getattr(request.app.state, "drain_token", None)
    presented = request.headers.get(DRAIN_TOKEN_HEADER, "")
    return bool(token) and bool(presented) and secrets.compare_digest(presented, token)
