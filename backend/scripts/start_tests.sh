#!/bin/bash
#
# Test-bootstrap: wait for the test database, apply migrations, run pytest.
# Pytest options live in ``backend/pyproject.toml`` (``[tool.pytest.ini_options]
# addopts``) so local ``pytest`` and this script behave identically.
#
set -e

echo "Waiting for test database to be ready..."
./scripts/wait-for-it.sh ${DATABASE_HOST:-db-test}:${DATABASE_PORT:-5432} -s -t 60 --strict -- echo "Database is ready"

echo "Running database migrations..."
alembic upgrade head

echo "Checking for model<->migration drift..."
alembic check

echo "Running tests..."
set +e
pytest ${PYTEST_ARGS:-}
pytest_status=$?
set -e
echo "PYTEST_EXIT=${pytest_status}"
exit ${pytest_status}
