#!/bin/bash
set -e

echo "Waiting for database to be ready..."
./scripts/wait-for-it.sh ${DATABASE_HOST:-db}:${DATABASE_PORT:-5432} -s -t 60 --strict -- echo "Database is ready"

echo "Running database migrations..."
alembic upgrade head

echo "Starting application..."
otel=""
[ -n "${OTEL_EXPORTER_OTLP_ENDPOINT}" ] && otel="opentelemetry-instrument"
exec $otel uvicorn \
    src.main:app \
    --proxy-headers \
    --host 0.0.0.0 \
    --port 8000
