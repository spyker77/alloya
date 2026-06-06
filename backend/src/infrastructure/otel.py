import logging

from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.infrastructure.db import engine

logger = logging.getLogger(__name__)

_tracer_provider: TracerProvider | None = None
_meter_provider: MeterProvider | None = None


def _disabled() -> bool:
    return CONFIG.ENVIRONMENT == EnvironmentEnum.TEST or not CONFIG.OTEL_EXPORTER_OTLP_ENDPOINT


def setup_otel(service_name: str) -> None:
    global _tracer_provider, _meter_provider
    if _tracer_provider is not None or _disabled():
        return

    base = CONFIG.OTEL_EXPORTER_OTLP_ENDPOINT.rstrip("/")
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": CONFIG.APP_VERSION,
            "deployment.environment": CONFIG.ENVIRONMENT.value,
        }
    )

    _tracer_provider = TracerProvider(resource=resource)
    _tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces")))
    trace.set_tracer_provider(_tracer_provider)

    _meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{base}/v1/metrics"))],
    )
    metrics.set_meter_provider(_meter_provider)

    # SQLAlchemy (not raw asyncpg) → ORM-aware DB spans for the async engine.
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
    HTTPXClientInstrumentor().instrument()
    RedisInstrumentor().instrument()
    LoggingInstrumentor().instrument(set_logging_format=False)  # add trace_id/span_id to logs (request_id replacement)

    logger.info("OpenTelemetry enabled (service=%s)", service_name)


def instrument_fastapi(app: FastAPI) -> None:
    if _disabled():
        return
    FastAPIInstrumentor.instrument_app(app)


def shutdown_otel() -> None:
    # Flush buffered spans/metrics before the pod exits, or recent telemetry is lost.
    if _tracer_provider is not None:
        _tracer_provider.shutdown()
    if _meter_provider is not None:
        _meter_provider.shutdown()
