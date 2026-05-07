import logging
import sys
from urllib.parse import parse_qsl

from src.config import CONFIG

# Global flag to prevent duplicate setup.
_logging_configured = False

# Query params whose values must NEVER appear in access logs. Most are PII or secret
# material that arrives via redirect URLs (e.g. YCLIENTS install callback signs the
# user's id/name/email/phone into base64+HMAC and appends them as ?user_data=...).
_SENSITIVE_QUERY_PARAMS = frozenset(
    {
        "user_data",
        "user_data_sign",
        "code",
        "token",
        "api_key",
        "apikey",
        "secret",
        "password",
        "auth",
    }
)


def _redact_query(value: str) -> str:
    if "?" not in value:
        return value
    path, _, query = value.partition("?")
    if not query:
        return value
    params = parse_qsl(query, keep_blank_values=True)
    if not params:
        return value
    # Build the query manually — urlencode would percent-encode the asterisks
    # in "***" as %2A%2A%2A, defeating the readability we want in logs.
    parts = [f"{k}=***" if k.lower() in _SENSITIVE_QUERY_PARAMS else f"{k}={v}" for k, v in params]
    return f"{path}?{'&'.join(parts)}"


class RedactSensitiveQueryParamsFilter(logging.Filter):
    # Walks LogRecord.args and rewrites any "/path?query" string so secret/PII
    # values are masked before the formatter emits them to stdout.
    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(_redact_query(a) if isinstance(a, str) else a for a in record.args)
        return True


def setup_logging(log_level: str | None = None) -> None:
    """Configure logging for the entire application.

    This should be called once at application startup. Subsequent calls
    are ignored to prevent duplicate handler registration.

    Args:
        log_level: Optional log level override (e.g., "DEBUG", "INFO").
                  If not provided, uses CONFIG.DEBUG to determine level.
    """
    global _logging_configured

    if _logging_configured:
        return

    # Determine log level.
    level = logging.DEBUG if CONFIG.DEBUG else logging.INFO
    if log_level:
        level = getattr(logging, log_level.upper(), level)

    # Configure the root logger.
    root_logger = logging.getLogger()
    root_logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    handler.setFormatter(formatter)
    root_logger.addHandler(handler)
    root_logger.setLevel(level)

    # Reduce noise from third-party libraries.
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.setLevel(logging.INFO)
    access_logger.addFilter(RedactSensitiveQueryParamsFilter())
    logging.getLogger("fastapi").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    _logging_configured = True
