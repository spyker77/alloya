import logging

from sentry_sdk.integrations.logging import _IGNORED_LOGGERS, EventHandler

from src.infrastructure.sentry import init_sentry
from src.logging_config import TELEMETRY_LOGGER


def test_telemetry_plumbing_never_becomes_a_sentry_event():
    init_sentry()

    assert f"{TELEMETRY_LOGGER}.*" in _IGNORED_LOGGERS
    handler = EventHandler(level=logging.ERROR)
    plumbing = logging.LogRecord(
        "opentelemetry.exporter.otlp.proto.http._log_exporter",
        logging.ERROR,
        __file__,
        1,
        "Failed to export logs batch due to timeout, max retries or shutdown.",
        None,
        None,
    )
    app_error = logging.LogRecord("src.handlers.call", logging.ERROR, __file__, 1, "boom", None, None)

    assert handler._can_record(plumbing) is False
    assert handler._can_record(app_error) is True
