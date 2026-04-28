import logging
import sys

from src.config import CONFIG

# Global flag to prevent duplicate setup.
_logging_configured = False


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
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    logging.getLogger("fastapi").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    _logging_configured = True
