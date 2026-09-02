from urllib.parse import urlsplit, urlunsplit


def _livekit_backend_url(base_url: str, path: str, websocket: bool) -> str:
    base = urlsplit(base_url)
    if base.scheme not in ("http", "https") or not base.netloc:
        raise ValueError("LIVEKIT_BACKEND_BASE_URL must be an absolute http(s) URL")
    if base.username is not None or base.password is not None or base.query or base.fragment:
        raise ValueError("LIVEKIT_BACKEND_BASE_URL must be an origin/path without credentials, query or fragment")
    try:
        _ = base.port  # Force validation of a malformed explicit port.
    except ValueError as exc:
        raise ValueError("LIVEKIT_BACKEND_BASE_URL has an invalid port") from exc
    if not path.startswith("/") or urlsplit(path).netloc:
        raise ValueError("LiveKit backend endpoint path must be absolute and hostless")

    scheme = {"http": "ws", "https": "wss"}[base.scheme] if websocket else base.scheme
    joined_path = f"{base.path.rstrip('/')}{path}"
    return urlunsplit((scheme, base.netloc, joined_path, "", ""))


def livekit_backend_url(base_url: str, path: str) -> str:
    return _livekit_backend_url(base_url, path, False)


def livekit_backend_websocket_url(base_url: str, path: str) -> str:
    return _livekit_backend_url(base_url, path, True)
