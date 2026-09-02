from collections.abc import Callable
from importlib.metadata import version as package_version

from yandex_ai_studio_sdk._utils.grpc import StreamResponseIteratorMixin

YANDEX_SDK_PACKAGE = "yandex-ai-studio-sdk"
BROKEN_STREAM_CALLBACK_VERSIONS = frozenset({"0.22.1"})


def _ignore_broken_stream_done_callback(_stream: object, _callback: Callable[[object], None]) -> None:
    return None


def install_yandex_stream_callback_compatibility() -> bool:
    """Suppress yandex-ai-studio-sdk 0.22.1's broken stream callback (#236)."""
    if package_version(YANDEX_SDK_PACKAGE) not in BROKEN_STREAM_CALLBACK_VERSIONS:
        return False
    if StreamResponseIteratorMixin.add_done_callback is _ignore_broken_stream_done_callback:
        return True
    StreamResponseIteratorMixin.add_done_callback = _ignore_broken_stream_done_callback
    return True
