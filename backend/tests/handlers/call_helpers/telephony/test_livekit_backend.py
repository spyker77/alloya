import pytest

from src.handlers.call_helpers.telephony.livekit_backend import livekit_backend_url, livekit_backend_websocket_url


@pytest.mark.parametrize(
    ("base", "builder", "expected"),
    [
        ("http://backend:8000", livekit_backend_url, "http://backend:8000/api/webhook/call/attach"),
        ("http://backend:8000/", livekit_backend_websocket_url, "ws://backend:8000/api/webhook/call/attach"),
        (
            "https://private.example/internal",
            livekit_backend_websocket_url,
            "wss://private.example/internal/api/webhook/call/attach",
        ),
    ],
)
def test_private_backend_url_preserves_origin_and_optional_path(base, builder, expected):
    assert builder(base, "/api/webhook/call/attach") == expected


@pytest.mark.parametrize(
    "base",
    [
        "backend:8000",
        "ws://backend:8000",
        "http://user:password@backend:8000",
        "http://backend:bad",
        "http://backend:8000?public=1",
        "http://backend:8000#public",
    ],
)
def test_private_backend_url_rejects_ambiguous_or_unsafe_bases(base):
    with pytest.raises(ValueError, match="LIVEKIT_BACKEND_BASE_URL"):
        livekit_backend_url(base, "/api/webhook/call/attach")


def test_private_backend_url_rejects_a_host_smuggled_in_the_endpoint_path():
    with pytest.raises(ValueError, match="endpoint path"):
        livekit_backend_url("http://backend:8000", "//public.example/media")
