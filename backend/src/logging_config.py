import logging
import os
import sys
from urllib.parse import parse_qsl

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

from src.config import CONFIG

_logging_configured = False

SENSITIVE_QUERY_PARAMS = {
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

HTTP_CLIENT_LOGGERS = ("httpx", "httpx2", "httpx_sse", "botocore", "aiobotocore")
TELEMETRY_LOGGER = "opentelemetry"


def _redact_query(value: str) -> str:
    if "?" not in value:
        return value
    path, _, query = value.partition("?")
    if not query:
        return value
    params = parse_qsl(query, keep_blank_values=True)
    if not params:
        return value
    parts = [f"{k}=***" if k.lower() in SENSITIVE_QUERY_PARAMS else f"{k}={v}" for k, v in params]
    return f"{path}?{'&'.join(parts)}"


class ExcludeTelemetryPlumbingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.name != TELEMETRY_LOGGER and not record.name.startswith(f"{TELEMETRY_LOGGER}.")


class RedactSensitiveQueryParamsFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(_redact_query(a) if isinstance(a, str) else a for a in record.args)
        return True


def setup_logging(log_level: str | None = None) -> None:
    global _logging_configured

    if _logging_configured:
        return

    level = logging.DEBUG if CONFIG.DEBUG else logging.INFO
    if log_level:
        level = getattr(logging, log_level.upper(), level)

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

    _add_otlp_log_export()

    access_logger = logging.getLogger("uvicorn.access")
    access_logger.setLevel(logging.INFO)
    access_logger.addFilter(RedactSensitiveQueryParamsFilter())
    logging.getLogger("fastapi").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    for http_client_logger in HTTP_CLIENT_LOGGERS:
        logging.getLogger(http_client_logger).setLevel(logging.WARNING)

    _logging_configured = True


def build_otlp_log_handler(processor: LogRecordProcessor) -> LoggingHandler:
    provider = LoggerProvider(resource=Resource.create())
    provider.add_log_record_processor(processor)
    handler = LoggingHandler(level=logging.NOTSET, logger_provider=provider, log_code_attributes=True)
    handler.addFilter(ExcludeTelemetryPlumbingFilter())
    return handler


def _add_otlp_log_export() -> None:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    logging.getLogger().addHandler(build_otlp_log_handler(BatchLogRecordProcessor(OTLPLogExporter())))


def route_uvicorn_to_root() -> None:
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
